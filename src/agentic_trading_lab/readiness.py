"""Typed eight-group source registry and local readiness continuity checks."""

from collections.abc import Iterable
from datetime import UTC, datetime
from itertools import pairwise
from typing import Literal, NamedTuple, Self

import psycopg
from pydantic import Field, model_validator

from .market import Listing
from .research_contracts import SCENARIOS, Identifier, ReadinessCheck, SourceRequirement, Text, _Record
from .research_pool import Database, transaction
from .simulator import ValidationError

SourceGroupName = Literal[
    "prices",
    "listing_lifecycle",
    "financials",
    "announcements_news",
    "ownership",
    "flows",
    "domestic_macro",
    "global_macro",
]
SourceFamily = Literal["market", "company", "participants", "macro"]
AdapterState = Literal["candidate", "enabled_fixture"]
AccessMethod = Literal[
    "local_fixture_json",
    "authenticated_rest_post",
    "authenticated_rest_get",
    "public_https_json_csv",
    "public_https_xbrl",
    "licensed_feed_unconfigured",
]

_GROUP_ORDER: tuple[tuple[SourceGroupName, SourceFamily, str], ...] = (
    ("prices", "market", "intraday or daily"),
    ("listing_lifecycle", "market", "daily and on change"),
    ("financials", "company", "on filing"),
    ("announcements_news", "company", "on release"),
    ("ownership", "company", "on disclosure"),
    ("flows", "participants", "provisional and final"),
    ("domestic_macro", "macro", "on release"),
    ("global_macro", "macro", "on release"),
)
_GROUP_FAMILY: dict[SourceGroupName, SourceFamily] = {
    group: family for group, family, _ in _GROUP_ORDER
}


class SourceRights(_Record):
    permitted_uses: tuple[Identifier, ...] = ()
    prohibited_uses: tuple[Identifier, ...] = Field(min_length=1)
    permitted_destinations: tuple[Identifier, ...] = Field(min_length=1)
    requires_authorization: bool
    summary: Text


class SourceRegistryEntry(_Record):
    source_id: Identifier
    label: Text
    family: SourceFamily
    groups: tuple[SourceGroupName, ...] = Field(min_length=1)
    adapter_state: AdapterState
    adapter_version: Identifier
    data_class: Literal["fictional", "historical"]
    access_method: AccessMethod
    cadence: Text
    expected_cadence_seconds: int | None = Field(default=None, gt=0)
    rights: SourceRights
    permitted_uses: tuple[Identifier, ...] = ()
    retention: Text
    dependencies: tuple[Identifier, ...] = ()
    unknowns: tuple[Text, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_registry_contract(self) -> Self:
        if len(set(self.groups)) != len(self.groups):
            raise ValueError("SourceRegistryEntry groups must be unique.")
        if any(_GROUP_FAMILY[group] != self.family for group in self.groups):
            raise ValueError("SourceRegistryEntry groups must belong to the declared family.")
        if self.permitted_uses != self.rights.permitted_uses:
            raise ValueError("permitted_uses must match rights.permitted_uses.")
        if "live_orders" not in self.rights.prohibited_uses:
            raise ValueError("All registered sources must prohibit live_orders.")
        if self.adapter_state == "candidate":
            if (
                self.data_class != "historical"
                or self.access_method == "local_fixture_json"
                or not self.rights.requires_authorization
                or self.permitted_uses != ()
                or "external_model" in self.rights.permitted_destinations
            ):
                raise ValueError("Candidate sources must remain historical, ungranted by default, and non-fixture.")
        else:
            if (
                self.data_class != "fictional"
                or self.access_method != "local_fixture_json"
                or self.rights.requires_authorization
                or "paper" not in self.permitted_uses
                or self.rights.permitted_destinations != ("local",)
                or "external_model" not in self.rights.prohibited_uses
            ):
                raise ValueError("Enabled fixtures must be local fictional inputs prohibiting external_model by default.")
        return self


class SourceGroupEntry(_Record):
    group: SourceGroupName
    family: SourceFamily
    cadence: Text
    entries: tuple[SourceRegistryEntry, ...] = Field(min_length=1)

    @property
    def candidates(self) -> tuple[str, ...]:
        return tuple(entry.source_id for entry in self.entries if entry.adapter_state == "candidate")

    @property
    def enabled_fixtures(self) -> tuple[str, ...]:
        return tuple(entry.source_id for entry in self.entries if entry.adapter_state == "enabled_fixture")

    @model_validator(mode="after")
    def validate_group(self) -> Self:
        if _GROUP_FAMILY[self.group] != self.family:
            raise ValueError("Group family mismatch.")
        seen: set[str] = set()
        for entry in self.entries:
            if self.group not in entry.groups:
                raise ValueError(f"Entry {entry.source_id} does not declare group {self.group}.")
            if entry.source_id in seen:
                raise ValueError(f"Duplicate source_id {entry.source_id} in group {self.group}.")
            seen.add(entry.source_id)
        if not self.candidates:
            raise ValueError(f"Group {self.group} must declare at least one candidate source.")
        return self

    def as_inventory_group(self) -> dict[str, object]:
        return {
            "group": self.group,
            "family": self.family,
            "cadence": self.cadence,
            "candidates": list(self.candidates),
            "enabled_fixtures": list(self.enabled_fixtures),
            "entries": [entry.model_dump(mode="json") for entry in self.entries],
        }


def _candidate(
    *,
    source_id: str,
    label: str,
    family: SourceFamily,
    groups: tuple[SourceGroupName, ...],
    adapter_version: str,
    access_method: AccessMethod,
    cadence: str,
    expected_cadence_seconds: int | None = None,
    rights_summary: str,
    retention: str,
    dependencies: tuple[str, ...],
    unknowns: tuple[str, ...],
) -> SourceRegistryEntry:
    prohibited = ("live_orders", "redistribution", "unapproved_external_model")
    rights = SourceRights(
        permitted_uses=(),
        prohibited_uses=prohibited,
        permitted_destinations=("local",),
        requires_authorization=True,
        summary=rights_summary,
    )
    return SourceRegistryEntry(
        source_id=source_id,
        label=label,
        family=family,
        groups=groups,
        adapter_state="candidate",
        adapter_version=adapter_version,
        data_class="historical",
        access_method=access_method,
        cadence=cadence,
        expected_cadence_seconds=expected_cadence_seconds,
        rights=rights,
        permitted_uses=rights.permitted_uses,
        retention=retention,
        dependencies=dependencies,
        unknowns=unknowns,
    )


def _fixture(
    *,
    source_id: str,
    label: str,
    family: SourceFamily,
    groups: tuple[SourceGroupName, ...],
    cadence: str,
    expected_cadence_seconds: int | None = None,
    dependencies: tuple[str, ...] = ("session_calendar",),
    unknowns: tuple[str, ...] = ("Synthetic engineering fixture only; zero real-market or predictive validity.",),
) -> SourceRegistryEntry:
    uses = ("paper", "replay")
    rights = SourceRights(
        permitted_uses=uses,
        prohibited_uses=("live_orders", "external_model"),
        permitted_destinations=("local",),
        requires_authorization=False,
        summary="Bundled fictional test fixture for offline software verification only; external AI blocked unless separately granted in tests.",
    )
    return SourceRegistryEntry(
        source_id=source_id,
        label=label,
        family=family,
        groups=groups,
        adapter_state="enabled_fixture",
        adapter_version="v1",
        data_class="fictional",
        access_method="local_fixture_json",
        cadence=cadence,
        expected_cadence_seconds=expected_cadence_seconds,
        rights=rights,
        permitted_uses=uses,
        retention="Immutable checkout/wheel fixture; disposable test database only.",
        dependencies=dependencies,
        unknowns=unknowns,
    )


# Candidates are not enabled connectors. Never infer their health from a fixture.
SOURCE_REGISTRY: tuple[SourceRegistryEntry, ...] = (
    # Market family: prices + listing lifecycle
    _candidate(
        source_id="angel-one",
        label="Angel One SmartAPI Historical Candles",
        family="market",
        groups=("prices",),
        adapter_version="angel-one-smartapi-v1",
        access_method="authenticated_rest_post",
        cadence="intraday (1m-60m) and daily OHLCV bars",
        expected_cadence_seconds=86400,
        rights_summary="Account holder API; verify SmartAPI terms for local archival, virtual paper simulation, and external AI exclusion before enabling.",
        retention="Local Parquet/PostgreSQL revisions only under active source_authorizations grant; quarantine or purge on expiry/revocation.",
        dependencies=("session_calendar", "dated_symbol_token_isin_map", "corporate_actions", "source_authorizations"),
        unknowns=(
            "Exact historical intraday lookback depth per venue",
            "BSE cash-equity symboltoken coverage completeness",
            "Written confirmation of automated retention and virtual-paper simulation rights",
        ),
    ),
    _candidate(
        source_id="upstox-analytics",
        label="Upstox Analytics V3 Historical Market Data",
        family="market",
        groups=("prices", "listing_lifecycle"),
        adapter_version="upstox-v3",
        access_method="authenticated_rest_get",
        cadence="daily from 2000 and minute/hour from 2022 plus daily instrument master",
        expected_cadence_seconds=86400,
        rights_summary="Personal historical analysis, local storage, and private paper trading permitted under Upstox API Usage Policy with owner grant; no redistribution or unapproved external AI.",
        retention="Owner-authorized local Parquet/PostgreSQL batches while grant is valid; never redistribute.",
        dependencies=("session_calendar", "nse_bse_isin_instrument_master", "corporate_actions", "source_authorizations"),
        unknowns=(
            "Account-specific analytics token expiry and rate-window enforcement under catch-up",
            "Historical delisted/merged ISIN continuity in current instrument master",
            "External-model transmission permission for derived price excerpts",
        ),
    ),
    _candidate(
        source_id="nse-listing-directory",
        label="NSE Equity Listing & Series Master",
        family="market",
        groups=("listing_lifecycle",),
        adapter_version="nse-listings-v1",
        access_method="public_https_json_csv",
        cadence="daily pre-open and on symbol/series/suspension change",
        expected_cadence_seconds=86400,
        rights_summary="Exchange website terms restrict automated scraping and redistribution; verify explicit archival and internal research rights first.",
        retention="Dated ISIN/series/surveillance snapshots only when explicitly authorized in source_authorizations.",
        dependencies=("session_calendar", "source_authorizations"),
        unknowns=(
            "Anti-bot/session-cookie blocks on unattended HTTPS fetches",
            "Exact publication timestamp of pre-open surveillance (ASM/GSM) stage changes",
            "Terms covering local historical retention of NSE master files",
        ),
    ),
    _candidate(
        source_id="bse-scrip-master",
        label="BSE Equity Scrip & Corporate Action Master",
        family="market",
        groups=("listing_lifecycle",),
        adapter_version="bse-listings-v1",
        access_method="public_https_json_csv",
        cadence="daily and on corporate action or group change",
        expected_cadence_seconds=86400,
        rights_summary="Publicly viewable exchange directory; verify BSE terms for automated retrieval, local storage, and Markdown export.",
        retention="Dated scrip-to-ISIN and ex-date records under explicit owner authorization.",
        dependencies=("session_calendar", "source_authorizations"),
        unknowns=(
            "Exact cutoff time when daily scrip status and T2T/group changes take effect",
            "Historical completeness for suspended or amalgamated scrips",
        ),
    ),
    _fixture(
        source_id="upstox-shaped-v1",
        label="Upstox-shaped local market fixture",
        family="market",
        groups=("prices", "listing_lifecycle"),
        cadence="fixed 4-session fictional batch",
        dependencies=("session_calendar",),
    ),
    _fixture(
        source_id="generic-v1",
        label="Generic provider-neutral local market fixture",
        family="market",
        groups=("prices", "listing_lifecycle"),
        cadence="fixed 4-session fictional batch",
        dependencies=("session_calendar",),
    ),
    # Company family: financials, announcements/news, ownership
    _candidate(
        source_id="nse-xbrl-financials",
        label="NSE Corporate Financial Results (XBRL)",
        family="company",
        groups=("financials",),
        adapter_version="nse-xbrl-v1",
        access_method="public_https_xbrl",
        cadence="quarterly and annual on exchange filing",
        rights_summary="Exchange-hosted statutory filings; verify automated download terms and external-AI processing rights before enabling.",
        retention="Immutable raw XBRL + SHA-256 revision receipts under active source_authorizations grant.",
        dependencies=("nse-listing-directory", "source_authorizations"),
        unknowns=(
            "Taxonomy version changes across banking/NBFC vs. non-financial issuers",
            "Standalone vs. consolidated restatement linkage across quarters",
            "Automated XBRL endpoint rate limits and session headers",
        ),
    ),
    _candidate(
        source_id="bse-xbrl-financials",
        label="BSE Corporate Financial Results (XBRL)",
        family="company",
        groups=("financials",),
        adapter_version="bse-xbrl-v1",
        access_method="public_https_xbrl",
        cadence="quarterly and annual on exchange filing",
        rights_summary="Exchange-hosted statutory filings; verify BSE terms for local retention and hosted-LLM passage transmission.",
        retention="Immutable raw XBRL + SHA-256 revision receipts under active source_authorizations grant.",
        dependencies=("bse-scrip-master", "source_authorizations"),
        unknowns=(
            "Taxonomy differences between Ind-AS quarterly and audited annual filings",
            "Lag between PDF board-outcome announcement and structured XBRL upload",
        ),
    ),
    _candidate(
        source_id="bse-corporate-announcements",
        label="BSE Regulation 30 Corporate Announcements",
        family="company",
        groups=("announcements_news",),
        adapter_version="bse-announcements-v1",
        access_method="public_https_json_csv",
        cadence="event-driven on exchange release",
        rights_summary="Public regulatory disclosures; verify BSE automated polling, archival, Obsidian export, and external-AI rights separately.",
        retention="Immutable announcement metadata and permitted text digests in isolated or authorized stores only.",
        dependencies=("bse-scrip-master", "source_authorizations"),
        unknowns=(
            "Exchange terms for automated polling cadence and attachment archival",
            "Scanned PDF attachment readability without external OCR",
            "External-AI rights for verbatim issuer filing excerpts",
        ),
    ),
    _candidate(
        source_id="nse-corporate-announcements",
        label="NSE Regulation 30 Corporate Announcements",
        family="company",
        groups=("announcements_news",),
        adapter_version="nse-announcements-v1",
        access_method="public_https_json_csv",
        cadence="event-driven on exchange release",
        rights_summary="Public regulatory disclosures subject to NSE website terms; automated access and external-AI transmission remain unverified.",
        retention="Authorized revision metadata and digests only while source_authorizations grant is active.",
        dependencies=("nse-listing-directory", "source_authorizations"),
        unknowns=(
            "WAF/cookie restrictions on non-browser HTTPS clients",
            "Deduplication key alignment when an identical filing appears on both NSE and BSE",
        ),
    ),
    _candidate(
        source_id="licensed-news-wire",
        label="Licensed Financial News Wire (Unselected)",
        family="company",
        groups=("announcements_news",),
        adapter_version="news-wire-v1",
        access_method="licensed_feed_unconfigured",
        cadence="intraday on release",
        rights_summary="No commercial news licence acquired; headlines/articles typically forbid archival and third-party LLM transmission.",
        retention="Prohibited until a written commercial agreement specifies retention and AI rights.",
        dependencies=("source_authorizations",),
        unknowns=(
            "Vendor selection, licensing cost, and redistribution/AI clauses",
            "Exact publication vs. receipt timestamps and retraction semantics",
        ),
    ),
    _candidate(
        source_id="nse-shareholding-pattern",
        label="NSE Shareholding Pattern & Promoter Pledge Filings",
        family="company",
        groups=("ownership",),
        adapter_version="nse-ownership-v1",
        access_method="public_https_xbrl",
        cadence="quarterly and event-driven SAST/pledge disclosures",
        rights_summary="Statutory Regulation 31 / SAST disclosures; verify automated download and external-AI rights before enabling.",
        retention="Dated issuer shareholding and pledge revisions under active source_authorizations grant.",
        dependencies=("nse-listing-directory", "source_authorizations"),
        unknowns=(
            "Promoter group reclassification tracking across quarters",
            "Exact exchange dissemination timestamp for SAST encumbrance updates",
        ),
    ),
    _candidate(
        source_id="bse-shareholding-pattern",
        label="BSE Shareholding Pattern & Encumbrance Filings",
        family="company",
        groups=("ownership",),
        adapter_version="bse-ownership-v1",
        access_method="public_https_xbrl",
        cadence="quarterly and event-driven SAST/pledge disclosures",
        rights_summary="Statutory Regulation 31 / SAST disclosures; verify BSE automated retrieval and external-AI rights before enabling.",
        retention="Dated issuer shareholding and pledge revisions under active source_authorizations grant.",
        dependencies=("bse-scrip-master", "source_authorizations"),
        unknowns=(
            "XBRL vs. HTML table schema shifts across historical quarters",
            "Alignment ofencumbered share counts with depository records",
        ),
    ),
    _fixture(
        source_id="fixture-exchange",
        label="Fictional exchange filing and ownership fixture",
        family="company",
        groups=("announcements_news", "ownership"),
        cadence="dated pre-cutoff and intraday correction test events",
    ),
    _fixture(
        source_id="fixture-wire",
        label="Fictional primary wire headline fixture",
        family="company",
        groups=("announcements_news",),
        cadence="dated intraday test headlines",
    ),
    _fixture(
        source_id="fixture-daily",
        label="Fictional daily syndicated press fixture",
        family="company",
        groups=("announcements_news",),
        cadence="dated syndicated test headlines",
    ),
    _fixture(
        source_id="fixture-report",
        label="Fictional secondary reprint fixture",
        family="company",
        groups=("announcements_news",),
        cadence="dated reprint test headlines",
    ),
    # Participants family: institutional flows
    _candidate(
        source_id="nsdl-fpi-flows",
        label="NSDL Daily Settled FPI Net Investment",
        family="participants",
        groups=("flows",),
        adapter_version="nsdl-fpi-v1",
        access_method="public_https_json_csv",
        cadence="daily settled T+1 aggregate report",
        expected_cadence_seconds=86400,
        rights_summary="Depository aggregate publication; verify NSDL portal terms for automated fetch, archival, and external-AI exclusion.",
        retention="Market-wide GLOBAL aggregate series only under active source_authorizations grant.",
        dependencies=("session_calendar", "source_authorizations"),
        unknowns=(
            "Portal reachability/TLS middlebox behavior from WSL/Docker networks",
            "Exact IST publication clock and holiday publication schedule",
        ),
    ),
    _candidate(
        source_id="exchange-provisional-flows",
        label="NSE/BSE Provisional End-of-Day FII/DII Cash Flows",
        family="participants",
        groups=("flows",),
        adapter_version="exchange-flows-v1",
        access_method="public_https_json_csv",
        cadence="daily post-close provisional aggregate",
        expected_cadence_seconds=86400,
        rights_summary="Exchange aggregate summary (GLOBAL market context only, never issuer-level); verify automated access and retention terms.",
        retention="Dated provisional vs. final GLOBAL flow vintages under active source_authorizations grant.",
        dependencies=("session_calendar", "source_authorizations"),
        unknowns=(
            "Reconciliation delta between post-close provisional and NSDL settled FPI totals",
            "Automated endpoint availability without browser cookies",
        ),
    ),
    _fixture(
        source_id="fixture-flows",
        label="Fictional provisional and final FII/FPI flow fixture",
        family="participants",
        groups=("flows",),
        cadence="dated provisional and 09:00 IST final revision test events",
    ),
    # Macro family: domestic + global macro
    _candidate(
        source_id="rbi-dbie",
        label="RBI DBIE Monetary, Liquidity & Policy Releases",
        family="macro",
        groups=("domestic_macro",),
        adapter_version="rbi-dbie-v1",
        access_method="public_https_json_csv",
        cadence="scheduled policy dates and weekly/monthly statistical releases",
        rights_summary="Public central-bank data with attribution; verify DBIE API/download terms and external-AI rights before enabling.",
        retention="Vintage-stamped macro releases with SHA-256 receipts under active source_authorizations grant.",
        dependencies=("source_authorizations",),
        unknowns=(
            "DBIE endpoint schema stability vs. downloadable CSV/XLSX tables",
            "Exact release timestamp precision for back-revisions",
        ),
    ),
    _candidate(
        source_id="fbil-reference-rates",
        label="FBIL USD/INR & Benchmark Reference Rates",
        family="macro",
        groups=("domestic_macro",),
        adapter_version="fbil-rates-v1",
        access_method="public_https_json_csv",
        cadence="daily business-day publication (delayed public availability)",
        expected_cadence_seconds=86400,
        rights_summary="FBIL terms restrict commercial/automated use and redistribution; keep strictly blocked until explicit licence/terms review passes.",
        retention="Blocked unless owner records explicit FBIL terms approval in source_authorizations.",
        dependencies=("session_calendar", "source_authorizations"),
        unknowns=(
            "Permissibility of personal/internal automated retrieval under FBIL website terms",
            "Public publication delay window vs. live benchmark subscription",
        ),
    ),
    _candidate(
        source_id="mospi-macro-releases",
        label="MoSPI CPI Inflation & IIP Releases",
        family="macro",
        groups=("domestic_macro",),
        adapter_version="mospi-v1",
        access_method="public_https_json_csv",
        cadence="monthly scheduled release with provisional/final revisions",
        rights_summary="Government open statistical releases; verify attribution and automated API/download terms in source_authorizations.",
        retention="Vintage-tracked monthly series under active source_authorizations grant.",
        dependencies=("source_authorizations",),
        unknowns=(
            "Structured machine-readable feed availability vs. press-release PDF tables",
            "Base-year rebasing and historical splice handling",
        ),
    ),
    _candidate(
        source_id="fed-board-h10-h15",
        label="Federal Reserve Board H.10 FX & H.15 Selected Interest Rates",
        family="macro",
        groups=("global_macro",),
        adapter_version="fed-board-v1",
        access_method="public_https_json_csv",
        cadence="daily/weekly business-day statistical release",
        expected_cadence_seconds=86400,
        rights_summary="US Federal Reserve public-domain statistical release; requires local source_authorizations registration for batch provenance.",
        retention="Vintage-stamped CSV revisions with SHA-256 receipts under active source_authorizations grant.",
        dependencies=("source_authorizations",),
        unknowns=(
            "US federal holiday missing-token ('ND') alignment against IST morning cutoffs",
            "External-AI policy when combined with restricted domestic sources",
        ),
    ),
    _candidate(
        source_id="us-eia-petroleum",
        label="US EIA Crude Oil & Petroleum Status Releases",
        family="macro",
        groups=("global_macro",),
        adapter_version="us-eia-v1",
        access_method="public_https_json_csv",
        cadence="daily spot and weekly petroleum status release",
        expected_cadence_seconds=86400,
        rights_summary="US EIA public statistical data (API key required for v2 API); register terms and external-AI scope in source_authorizations.",
        retention="Vintage-stamped series revisions under active source_authorizations grant.",
        dependencies=("source_authorizations",),
        unknowns=(
            "EIA v2 API key registration and rate/backfill window behavior",
            "Spot benchmark revision latency around US holidays",
        ),
    ),
    _fixture(
        source_id="fixture-statistics",
        label="Fictional FX and crude-oil macro release fixture",
        family="macro",
        groups=("domestic_macro", "global_macro"),
        cadence="15-minute replay and pre-cutoff/intraday revision test events",
        expected_cadence_seconds=900,
    ),
)

_REGISTRY_BY_ID: dict[str, SourceRegistryEntry] = {}
for _item in SOURCE_REGISTRY:
    if _item.source_id in _REGISTRY_BY_ID:
        raise RuntimeError(f"Duplicate SourceRegistryEntry source_id: {_item.source_id}")
    _REGISTRY_BY_ID[_item.source_id] = _item

SOURCE_GROUPS: tuple[SourceGroupEntry, ...] = tuple(
    SourceGroupEntry(
        group=group,
        family=family,
        cadence=cadence,
        entries=tuple(entry for entry in SOURCE_REGISTRY if group in entry.groups),
    )
    for group, family, cadence in _GROUP_ORDER
)


def registry_entry(source_id: str) -> SourceRegistryEntry | None:
    """Return the immutable SourceRegistryEntry for source_id, if registered."""
    return _REGISTRY_BY_ID.get(source_id)


class _Sample(NamedTuple):
    source: str
    adapter: str
    observed: datetime
    auth: str
    permission: str
    configured: bool | None
    coverage: str
    failure: str | None
    receipt: datetime | None
    cadence: int
    limit: int
    stored: bool

    @property
    def allowed(self) -> bool:
        return (not self.failure and self.configured is True and self.permission == "permitted"
                and self.auth in ("authenticated", "not_required"))


def source_inventory(dsn: Database, *, at: datetime | None = None) -> dict:
    """Report local observations and matched journal deliveries, never probe providers."""
    now = at if at is not None else datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValidationError("Source inventory requires a timezone-aware clock.")
    with transaction(dsn, read_only=True) as conn:
        rows = conn.execute("""
            WITH samples AS (
                SELECT o.*, row_number() OVER (
                    PARTITION BY source_id, adapter_version ORDER BY observed_at DESC
                ) AS n
                FROM research_v1.readiness_observations o
                WHERE data_class='fictional' AND purpose='paper' AND destination='local'
                  AND observed_at <= %s
            )
            SELECT s.source_id, s.adapter_version, s.observed_at, s.authentication, s.permission,
                   s.configured, s.coverage, s.failure_category, s.last_valid_receipt_at,
                   s.expected_cadence_seconds, s.max_age_seconds,
                   (SELECT count(*) = 1 FROM research_v1.market_events e
                    WHERE e.event_id=s.source_ref AND e.source_id=s.source_id
                      AND e.received_at=s.last_valid_receipt_at AND e.available_from <= s.observed_at
                      AND NOT EXISTS (SELECT 1 FROM research_v1.market_events other
                                      WHERE other.event_id=e.event_id AND other.content_hash<>e.content_hash))
            FROM samples s WHERE n <= 100
            ORDER BY s.source_id, s.adapter_version, s.observed_at
        """, (now,)).fetchall()
    streams: dict[tuple[str, str], list[_Sample]] = {}
    for row in rows:
        sample = _Sample(*row)
        streams.setdefault((sample.source, sample.adapter), []).append(sample)
    sources = []
    for (source, adapter), samples in streams.items():
        latest = samples[-1]
        deliveries = [(r.receipt, r.cadence) for r in samples if r.stored and r.receipt is not None]
        last = deliveries[-1][0] if deliveries else None
        gaps = sum(not 0 <= (b - a).total_seconds() <= cadence
                   for (a, cadence), (b, _) in pairwise(deliveries))
        age = (now - last).total_seconds() if last is not None else None
        fresh = "unknown" if age is None else "stale" if age >= latest.limit else "fresh"
        continuity = "insufficient_evidence"
        if not latest.allowed:
            continuity = "blocked"
        elif gaps or latest.coverage != "complete" or (age is not None and (age > latest.cadence or age >= latest.limit)):
            continuity = "gap"
        elif len({stamp for stamp, _ in deliveries}) >= 2 and all(
            r.stored and r.allowed and r.coverage == "complete" for r in samples
        ):
            continuity = "on_cadence"
        entry = registry_entry(source)
        sources.append(dict(source_id=source, adapter_version=adapter,
                            adapter_state=entry.adapter_state if entry is not None else "unregistered",
                            observed_at=latest.observed,
                            configured=latest.configured, authentication=latest.auth, permission=latest.permission,
                            coverage=latest.coverage, failure_category=latest.failure, last_valid_receipt_at=latest.receipt,
                            latest_storage_matched=latest.stored, last_matched_receipt_at=last,
                            expected_cadence_seconds=latest.cadence, max_age_seconds=latest.limit,
                            freshness=fresh, gap_intervals=gaps, samples=len(samples), continuity=continuity))
    return {"evaluated_at": now, "data_class": "fictional", "purpose": "paper", "destination": "local",
            "provider_access": "unverified",
            "groups": [group.as_inventory_group() for group in SOURCE_GROUPS],
            "sources": sources}


def _latest(conn: psycopg.Connection, requirement: SourceRequirement, at: datetime,
            before_cutoff: bool) -> ReadinessCheck:
    row = conn.execute("""
        SELECT observed_at, source_ref, configured, authentication, permission,
               COALESCE(last_valid_receipt_at, max(last_valid_receipt_at) OVER ()),
               expected_cadence_seconds, max_age_seconds, coverage, failure_category
        FROM research_v1.readiness_observations
        WHERE source_id = %(source_id)s AND adapter_version = %(adapter_version)s
          AND data_class = %(data_class)s AND purpose = %(purpose)s AND destination = %(destination)s
          AND observed_at <= %(at)s AND (NOT %(strict)s OR observed_at < %(at)s)
        ORDER BY observed_at DESC LIMIT 1
    """, {**requirement.model_dump(), "at": at, "strict": before_cutoff}).fetchall()
    if not row:
        return ReadinessCheck(requirement=requirement, evaluated_at=at)
    observed, ref, configured, auth, permission, receipt, cadence, limit, coverage, failure = row[0]
    return ReadinessCheck(
        requirement=requirement, evaluated_at=at, observed_at=observed, source_ref=ref,
        configured=configured, authentication=auth, permission=permission, last_valid_receipt_at=receipt,
        expected_cadence_seconds=cadence, max_age_seconds=limit, coverage=coverage, failure_category=failure,
    )


def scenario_checks(conn: psycopg.Connection, scenario: str, at: datetime, *,
                    before_cutoff: bool = False) -> tuple[ReadinessCheck, ...]:
    if at.utcoffset() is None:
        raise ValidationError("Readiness requires a timezone-aware clock.")
    return tuple(_latest(conn, requirement, at, before_cutoff) for requirement in SCENARIOS[scenario])


def readiness_summary(check: ReadinessCheck) -> dict:
    receipt = check.last_valid_receipt_at
    age = (check.evaluated_at - receipt).total_seconds() if receipt is not None else None
    freshness = "unknown"
    if age is not None and check.max_age_seconds is not None:
        freshness = "stale" if age >= check.max_age_seconds else "fresh"
    problems = []
    if check.observed_at is None:
        problems.append(("unverified", "No observation recorded"))
    else:
        if check.permission == "denied":
            problems.append(("denied", "Permission denied"))
        if check.failure_category:
            problems.append(("failed", f"Check failed: {check.failure_category}"))
        if check.authentication == "failed":
            problems.append(("failed", "Authentication failed"))
        if check.configured is False:
            problems.append(("unconfigured", "Not configured"))
        if freshness == "stale":
            problems.append(("stale", "Last valid receipt expired"))
        if check.configured is None:
            problems.append(("unverified", "Configuration unknown"))
        if check.authentication == "unknown":
            problems.append(("unverified", "Authentication unknown"))
        if check.permission == "unknown":
            problems.append(("unverified", "Permission unknown"))
        if freshness == "unknown":
            problems.append(("unverified", "Freshness unknown"))
    if check.coverage != "complete":
        problems.append(("unverified", f"{check.coverage.capitalize()} coverage"))

    status = problems[0][0] if problems else "verified"
    return {
        **check.requirement.model_dump(mode="json"),
        **check.model_dump(mode="json", exclude={"requirement", "source_ref"}),
        "status": status, "freshness": freshness, "age_seconds": age,
        "reason": "; ".join(reason for _, reason in problems) or "All scenario checks passed",
        "blocks_entry": check.requirement.required and status != "verified",
    }


def readiness_blocks(checks: tuple[ReadinessCheck, ...], listings: Iterable[Listing]) -> dict[tuple[str, str], str]:
    reasons: dict[str, list[str]] = {}
    for check in checks:
        summary = readiness_summary(check)
        if summary["blocks_entry"]:
            for code in check.requirement.securities:
                reasons.setdefault(code, []).append(f"{check.requirement.source_id}: {summary['reason']}")
    return {(row.security.code, row.venue): "; ".join(reasons[row.security.code])
            for row in listings if row.security.code in reasons}
