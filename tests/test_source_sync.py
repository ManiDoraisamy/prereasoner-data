"""Hermetic parser and validation tests for source-owned reference synchronization.

Run: python -m tests.test_source_sync
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tarfile
import zipfile
from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from db.reference_grants import approved_reference_targets
from db.sync import build_wikipedia
from db.sync._conn import _connection_kwargs
from db.sync.build_exchange_rate import (
    CARRY_FORWARD_DAYS,
    build_rows,
    ensure_rate_columns,
    load_active_history,
    rate_column_name,
)
from db.sync.migrations import MIGRATIONS, latest_schema_version
from db.sync.releases import activate_validated_release
from db.sync.sources.cdc.sync import parse_archive as parse_cdc
from db.sync.sources.cldr.sync import parse_archive as parse_cldr
from db.sync.sources.cldr.sync import validate as validate_cldr
from db.sync.sources.common import _require_https
from db.sync.sources.ec_tedb.sync import parse_snapshot as parse_tedb
from db.sync.sources.ecb.sync import parse_archive as parse_ecb
from db.sync.sources.geonames.sync import parse_archives as parse_geonames
from db.sync.sources.google_libphonenumber.sync import parse_archive as parse_libphone
from db.sync.sources.iana.sync import ZONE_SOURCE_FILES
from db.sync.sources.iana.sync import parse_archive as parse_iana
from db.sync.sources.loinc.sync import parse_archive as parse_loinc
from db.sync.sources.nager_date.sync import parse_snapshot as parse_nager
from db.sync.sources.nlm_cde.sync import parse_snapshot as parse_nlm
from db.sync.sources.who.sync import parse_snapshot as parse_who
from db.sync.sources.wikidata.sync import parse_snapshot as parse_wikidata_labels
from engine.enrichment.registry import REGISTRY, PostgresStorage, QualifiedRelation


def _iana_archive(*, unknown_zone: bool = False) -> bytes:
    french_zone = "Europe/Limbo" if unknown_zone else "Europe/Paris"
    files = {
        "iso3166.tab": "FR\tFrance\nUS\tUnited States\n",
        "zone1970.tab": (
            f"FR\t+4852+00220\t{french_zone}\n"
            "US\t+404251-0740023\tAmerica/New_York\tEastern\n"
        ),
        "backward": "Link\tEurope/Paris\tEurope/Monaco-Old\n",
    }
    files.update({name: "" for name in ZONE_SOURCE_FILES})
    files["europe"] = "Zone\tEurope/Paris\t0:09:21\t-\tLMT\t1891\n"
    files["northamerica"] = "Zone America/New_York -4:56:02 - LMT 1883\n"
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w:gz") as archive:
        for name, content in files.items():
            payload = content.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return target.getvalue()


def test_source_downloads_require_absolute_https_urls():
    assert _require_https("https://example.com/source.zip") == "https://example.com/source.zip"
    for unsafe in ("http://example.com/source.zip", "file:///tmp/source.zip", "/tmp/source.zip"):
        try:
            _require_https(unsafe)
            raise AssertionError
        except ValueError:
            pass


def _cldr_archive() -> bytes:
    supplemental = """<supplementalData>
      <codeMappings>
        <territoryCodes type="FR" numeric="250" alpha3="FRA" fips10="FR"/>
        <currencyCodes type="EUR" numeric="978"/>
      </codeMappings>
      <currencyData>
        <fractions><info iso4217="DEFAULT" digits="2" rounding="0"/></fractions>
        <region iso3166="FR"><currency iso4217="EUR" from="1999-01-01"/></region>
      </currencyData>
    </supplementalData>"""
    metadata = """<supplementalData><metadata><alias>
      <territoryAlias type="FX" replacement="FR" reason="deprecated"/>
    </alias></metadata></supplementalData>"""
    units = """<supplementalData>
      <unitPrefixes><unitPrefix type="kilo" symbol="k" power10="3"/></unitPrefixes>
      <unitConstants><unitConstant constant="ft_to_m" value="0.3048"/></unitConstants>
      <unitQuantities><unitQuantity baseUnit="meter" quantity="length" status="simple"/></unitQuantities>
      <convertUnits><convertUnit source="foot" baseUnit="meter" factor="ft_to_m" systems="ussystem"/></convertUnits>
      <unitPreferenceData><unitPreferences category="length" usage="default">
        <unitPreference regions="001">meter</unitPreference>
      </unitPreferences></unitPreferenceData>
      <metadata><alias><unitAlias type="metre" replacement="meter" reason="deprecated"/></alias></metadata>
    </supplementalData>"""
    locale = """<ldml>
      <localeDisplayNames><territories><territory type="FR">France</territory></territories></localeDisplayNames>
      <numbers><currencies><currency type="EUR">
        <displayName>Euro</displayName><displayName count="one">euro</displayName><symbol>EUR</symbol>
      </currency></currencies></numbers>
    </ldml>"""
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        root = "cldr-release-test"
        archive.writestr(f"{root}/common/supplemental/supplementalData.xml", supplemental)
        archive.writestr(f"{root}/common/supplemental/supplementalMetadata.xml", metadata)
        archive.writestr(f"{root}/common/supplemental/units.xml", units)
        archive.writestr(f"{root}/common/main/en.xml", locale)
    return target.getvalue()


def test_iana_parser_preserves_source_boundaries():
    data = parse_iana(_iana_archive(), enforce_minimums=False)
    assert data.countries == (("FR", "France"), ("US", "United States"))
    assert data.zones == ("America/New_York", "Europe/Paris")
    assert data.aliases == (("Europe/Monaco-Old", "Europe/Paris"),)
    assert ("FR", "Europe/Paris") in data.country_zones
    assert ("America/New_York", "+404251-0740023", "Eastern") in data.locations


def test_iana_parser_rejects_unknown_zone():
    try:
        parse_iana(_iana_archive(unknown_zone=True), enforce_minimums=False)
        raise AssertionError("expected unknown-zone validation failure")
    except ValueError as exc:
        assert "unknown canonical timezone" in str(exc)


def test_cldr_parser_keeps_codes_displays_temporal_rows_and_units_separate():
    data = parse_cldr(_cldr_archive(), enforce_minimums=False)
    assert data.territory_codes == (("FR", "250", "FRA", "FR"),)
    assert data.territory_names == (("en", "FR", "", "", "France"),)
    assert data.currency_codes == (("EUR", "978"),)
    assert len(data.currency_names) == 2 and data.currency_symbols[0][-1] == "EUR"
    assert data.territory_currencies == (("FR", 0, "EUR", date(1999, 1, 1), None, True),)
    assert data.unit_conversions[0][:3] == ("foot", "meter", "ft_to_m")
    assert data.unit_preferences[0][-1] == "meter"


def test_cldr_validation_rejects_duplicate_semantic_keys():
    data = parse_cldr(_cldr_archive(), enforce_minimums=False)
    duplicate = replace(data, territory_names=data.territory_names + data.territory_names)
    try:
        validate_cldr(duplicate, enforce_minimums=False)
        raise AssertionError("expected duplicate-key validation failure")
    except ValueError as exc:
        assert "territory-name" in str(exc)


def _zip_file(name: str, content: str) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content)
    return target.getvalue()


def test_ecb_parser_expands_non_missing_rates_only():
    archive = _zip_file(
        "eurofxref-hist.csv", "Date,USD,JPY,\n2026-01-02,1.2,180,\n2026-01-01,N/A,179,\n"
    )
    data = parse_ecb(archive, enforce_minimums=False)
    assert data.rates == (
        ("2026-01-02", "USD", Decimal("1.2")),
        ("2026-01-02", "JPY", Decimal(180)),
        ("2026-01-01", "JPY", Decimal(179)),
    )


class _RecordingCursor:
    def __init__(self, rows=()):
        self.statements = []
        self.rows = list(rows)

    def execute(self, statement, params=None):
        self.statements.append(str(statement))

    def fetchall(self):
        return list(self.rows)


def test_exchange_rate_builder_uses_the_active_release_ledger():
    cursor = _RecordingCursor([
        ("sha256:z-old", date(2026, 1, 1), "USD", Decimal("1.2")),
        ("sha256:z-old", date(2026, 1, 1), "JPY", Decimal(180)),
    ])
    release_id, history = load_active_history(cursor)
    assert release_id == "sha256:z-old"
    assert history[0] == (date(2026, 1, 1), "USD", Decimal("1.2"))
    assert "r.status = 'active'" in cursor.statements[0]
    assert "MAX(release_id)" not in cursor.statements[0]


def test_exchange_rate_builder_upgrades_bootstrap_spine_before_insert():
    cursor = _RecordingCursor()
    columns = ensure_rate_columns(cursor, ["EUR", "USD", "JPY"])
    assert columns == ["rate_to_eur", "rate_to_usd", "rate_to_jpy"]
    assert "CREATE TABLE IF NOT EXISTS knowledgebase.\"exchange_rate\"" in cursor.statements[0]
    assert cursor.statements[1:] == [
        'ALTER TABLE knowledgebase."exchange_rate" ADD COLUMN IF NOT EXISTS source_release_id text',
        'ALTER TABLE knowledgebase."exchange_rate" ADD COLUMN IF NOT EXISTS "rate_to_eur" numeric(58,20)',
        'ALTER TABLE knowledgebase."exchange_rate" ADD COLUMN IF NOT EXISTS "rate_to_usd" numeric(58,20)',
        'ALTER TABLE knowledgebase."exchange_rate" ADD COLUMN IF NOT EXISTS "rate_to_jpy" numeric(58,20)',
        'ALTER TABLE knowledgebase."exchange_rate" ALTER COLUMN "rate_to_eur" TYPE numeric(58,20) USING "rate_to_eur"::numeric, ALTER COLUMN "rate_to_usd" TYPE numeric(58,20) USING "rate_to_usd"::numeric, ALTER COLUMN "rate_to_jpy" TYPE numeric(58,20) USING "rate_to_jpy"::numeric',
    ]
    try:
        rate_column_name("USD; DROP TABLE"); raise AssertionError
    except ValueError:
        pass


def test_exchange_rate_builder_carries_active_series_past_build_day():
    # Regression: the horizon was max(last_print, today), so a table built on Tuesday had NO rows
    # for Wednesday's as_of — every (currency, date) join missed and the flagship demo DECLINED the
    # morning after each build. The horizon must LEAD today by the carry-forward window (the same
    # rule weekends already used: a day without a print carries the previous business day), and the
    # window stays bounded so a long-stale table declines rather than converting at an old rate.
    history = [
        (date(2026, 8, 14), "USD", Decimal("1.16")),
        (date(2026, 8, 14), "GBP", Decimal("0.86")),
        (date(2026, 8, 14), "CYP", Decimal("0.58")),   # retired: no later print
        (date(2026, 8, 17), "USD", Decimal("1.20")),
        (date(2026, 8, 17), "GBP", Decimal("0.87")),
    ]
    rows, _ = build_rows(history, today=date(2026, 8, 18))
    by = {(code, day): (rates, source_day) for code, day, rates, source_day in rows}

    assert ("GBP", date(2026, 8, 19)) in by, "the day AFTER the build must be covered"
    assert ("GBP", date(2026, 8, 17 + CARRY_FORWARD_DAYS)) in by, "the window past the last print is covered"
    assert ("GBP", date(2026, 8, 18 + CARRY_FORWARD_DAYS)) not in by,         "past the window it declines, never converts at an arbitrarily old rate"
    carried, source_day = by[("GBP", date(2026, 8, 19))]
    assert carried["USD"] == Decimal("1.20") / Decimal("0.87"), "carried rate is the true last print"
    assert source_day == date(2026, 8, 17), "updated_at keeps the TRUE publication date"
    assert ("CYP", date(2026, 8, 19)) not in by, "retired series never fabricate past their last print"


def test_rebuilding_a_stale_feed_does_not_make_its_rates_current():
    # A release review (2026-10-07): the window ran from the BUILD day, so rebuilding a feed whose last print
    # was January 1 on February 1 made that rate valid through February 8, 38 days after it was published.
    # A foreign rate carries the window past its own last print; EUR's identity rows still lead the build.
    history = [(date(2026, 1, 1), "USD", Decimal("2"))]
    rows, _ = build_rows(history, today=date(2026, 2, 1))
    by = {(code, day): (rates, source_day) for code, day, rates, source_day in rows}
    assert ("USD", date(2026, 1, 1 + CARRY_FORWARD_DAYS)) in by
    assert ("USD", date(2026, 1, 2 + CARRY_FORWARD_DAYS)) not in by, "no USD rate past its window"
    assert ("USD", date(2026, 2, 8)) not in by
    eur, _ = by[("EUR", date(2026, 2, 8))]
    assert eur["EUR"] == Decimal("1") and eur.get("USD") is None, eur


class _CatalogCursor:
    """A tiny stand-in for the `knowledgebase` schema: {table name -> row count}.

    Models only the additive statements build_wikipedia issues. Quoted identifiers are decoded
    like PostgreSQL so labels containing quotes exercise the real interpolation boundary.
    """

    def __init__(self, tables, labels):
        self.tables = dict(tables)
        self.labels = dict(labels)
        self.statements = []
        self._rows = []

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        self.statements.append(sql)
        names = [value.replace('""', '"') for value in re.findall(r'"((?:""|[^"])*)"', sql)]
        if sql.startswith(("CREATE SCHEMA", "ALTER TABLE")):
            self._rows = []
        elif sql.startswith("SELECT qid, label FROM"):
            self._rows = list(self.labels.items())
        elif "information_schema.tables WHERE table_schema=%s" in sql:
            self._rows = [(1,)] if params[1] in self.tables else []
        elif "information_schema.columns" in sql:
            self._rows = [(1,)] if params[0] in self.tables else []
        elif sql.startswith("CREATE TABLE"):
            target, source = names[0], names[-1]
            if source not in self.tables:
                raise RuntimeError(f'relation "knowledgebase.{source}" does not exist')
            self.tables[target] = 0; self._rows = []
        else:
            raise AssertionError(f"unmodelled statement: {sql}")

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _CatalogConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def commit(self):
        pass


def _run_wikipedia_build(tables, labels, leaf_qid):
    """Drive the additive build_wikipedia precreator against the fake catalog."""
    cursor = _CatalogCursor(tables, labels)
    with patch.object(build_wikipedia, "connect", lambda: _CatalogConnection(cursor)), \
            patch.object(build_wikipedia, "_leaf_qid", lambda: dict(leaf_qid)), \
            patch.object(sys, "argv", ["build_wikipedia.py"]), \
            contextlib.redirect_stdout(io.StringIO()):
        build_wikipedia.main()
    return cursor


def test_wikipedia_build_never_drops_a_leaf_named_by_its_own_exact_label():
    # Regression: `label` is the EXACT Wikidata label and `leaf` the snake mirror name, and BOTH
    # live in `knowledgebase`. For every single-word label ("city", "country", "film", "taxon")
    # they are the same string, so the unconditional rebuild dropped the SOURCE table CASCADE and
    # then ran CREATE TABLE ... (LIKE <the table it had just dropped>).
    cursor = _run_wikipedia_build(
        tables={"city": 180, "academic_journal": 25505},
        labels={"Q515": "city", "Q737498": "academic journal"},
        leaf_qid={"city": "Q515", "academic_journal": "Q737498"},
    )
    assert cursor.tables["city"] == 180, "the source mirror table must survive the rebuild"
    assert not [s for s in cursor.statements if s.startswith("DROP")]
    assert cursor.tables["academic journal"] == 0, "a genuine alias is still created, empty"


def test_wikipedia_build_preserves_an_existing_alias_table():
    cursor = _run_wikipedia_build(
        tables={"academic_journal": 0, "academic journal": 25505},
        labels={"Q737498": "academic journal"},
        leaf_qid={"academic_journal": "Q737498"},
    )
    assert cursor.tables["academic journal"] == 25505
    assert not [s for s in cursor.statements if s.startswith("DROP")]


def test_wikipedia_build_disambiguates_a_label_owned_by_another_leafs_mirror():
    # The same collision one step removed: a leaf's exact label matches a DIFFERENT leaf's snake
    # mirror name. The alias is still wanted, but never under a name that owns a source table.
    cursor = _run_wikipedia_build(
        tables={"borough": 0, "city": 42},
        labels={"Q5195043": "city", "Q515": "city"},
        leaf_qid={"borough": "Q5195043", "city": "Q515"},
    )
    assert cursor.tables["city"] == 42, "another leaf's mirror table is not a drop target"
    assert "city (Q5195043)" in cursor.tables, "the alias is created under a qid-disambiguated name"


def test_wikipedia_build_quotes_labels_and_preserves_disambiguation_suffix():
    cursor = _run_wikipedia_build(
        tables={"journal": 0, "borough": 0, "city": 42},
        labels={"Q1": 'Journal "A"', "Q5195043": "city" * 30, "Q515": "city" * 30},
        leaf_qid={"journal": "Q1", "borough": "Q5195043", "city": "Q515"},
    )
    assert 'Journal "A"' in cursor.tables
    assert any('"Journal ""A"""' in statement for statement in cursor.statements)
    collision = next(name for name in cursor.tables if name.endswith(" (Q515)"))
    assert len(collision.encode("utf-8")) <= 63
    assert collision != "city"


def test_cdc_parser_preserves_hierarchy_and_metadata():
    xml = """<ICD10CM.tabular><chapter><section><diag>
      <name>A00</name><desc>Parent</desc><includes><note>Included</note></includes>
      <diag><name>A00.0</name><desc>Leaf</desc></diag>
    </diag></section></chapter></ICD10CM.tabular>"""
    data = parse_cdc(_zip_file("icd10cm-tabular.xml", xml), enforce_minimums=False)
    assert data.codes[0][:6] == ("A00", "Parent", "", 0, 1, False)
    assert data.codes[1][:6] == ("A00.0", "Leaf", "A00", 1, 2, True)
    assert json.loads(data.codes[0][-1]) == {"includes": {"note": "Included"}}


def test_libphonenumber_parser_uses_calling_code_for_non_geographic_keys():
    xml = """<phoneNumberMetadata><territories>
      <territory id="001" countryCode="800" internationalPrefix="00">
        <generalDesc><possibleLengths national="8"/><nationalNumberPattern>\\d{8}</nationalNumberPattern></generalDesc>
      </territory>
      <territory id="001" countryCode="808" internationalPrefix="00">
        <generalDesc><possibleLengths national="8"/><nationalNumberPattern>\\d{8}</nationalNumberPattern></generalDesc>
      </territory>
    </territories></phoneNumberMetadata>"""
    archive = _zip_file("x/resources/PhoneNumberMetadata.xml", xml)
    data = parse_libphone(archive, enforce_minimums=False)
    assert {(row[0], row[1]) for row in data.territories} == {("001", "800"), ("001", "808")}
    assert {(row[0], row[1]) for row in data.number_patterns} == {("001", "800"), ("001", "808")}


def test_geonames_parser_preserves_source_rows_and_scope():
    postal = _zip_file(
        "allCountries.txt", "FR\t75001\tParis\tIle-de-France\t11\tParis\t75\t\t\t48.86\t2.34\t6\n"
    )
    place = _zip_file(
        "cities5000.txt",
        "2988507\tParis\tParis\tParis\t48.85341\t2.3488\tP\tPPLC\tFR\t\t11\t75\t\t\t2138551\t42\t42\tEurope/Paris\t2025-09-12\n",
    )
    data = parse_geonames(postal, place, enforce_minimums=False)
    assert data.postal_codes[0][:4] == (0, "FR", "75001", "Paris")
    assert data.places[0][0:3] == ("2988507", "Paris", "Paris")


def test_nager_parser_keeps_subdivision_and_type_relations():
    payload = {
        "countries": [{"countryCode": "FR", "name": "France"}],
        "holiday_sets": [{"countryCode": "FR", "year": 2026, "holidays": [{
            "date": "2026-01-01", "name": "New Year's Day", "countryCode": "FR",
            "nationalHoliday": True, "subdivisionCodes": ["FR-75"],
            "holidayTypes": ["Public", "Bank"],
        }]}],
    }
    data = parse_nager(json.dumps(payload).encode(), enforce_minimums=False)
    assert data.holidays[0][0] == "FR:2026:0"
    assert data.subdivisions == (("FR:2026:0", "FR-75"),)
    assert data.types == (("FR:2026:0", "Public"), ("FR:2026:0", "Bank"))


def test_tedb_parser_preserves_rate_category_and_codes():
    xml = """<env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/">
      <env:Body><r:retrieveVatRatesRespMsg
       xmlns:r="urn:ec.europa.eu:taxud:tedb:services:v1:IVatRetrievalService"
       xmlns="urn:ec.europa.eu:taxud:tedb:services:v1:IVatRetrievalService:types">
        <additionalInformation/><vatRateResults><memberState>FR</memberState><type>REDUCED</type>
        <rate><type>REDUCED_RATE</type><value>5.5</value></rate>
        <situationOn>2026-07-01+02:00</situationOn>
        <cnCodes><code><value>01</value><description>Animals</description></code></cnCodes>
        <category><identifier>FOODSTUFFS</identifier><description>Food</description></category>
        <comment>Source comment</comment></vatRateResults>
      </r:retrieveVatRatesRespMsg></env:Body></env:Envelope>"""
    data = parse_tedb(xml.encode(), enforce_minimums=False)
    assert data.rates[0][1:8] == (
        "FR", "REDUCED", "REDUCED_RATE", Decimal("5.5"), "2026-07-01",
        "FOODSTUFFS", "Food",
    )
    assert data.cn_codes == ((0, "01", "Animals"),)
    assert data.country_metadata == ()
    assert data.response_status(("DE", "FR")) == (
        ("DE", True, 0, None, None, False),
        ("FR", True, 1, None, None, False),
    )


def test_tedb_parser_distinguishes_optional_metadata_from_absence():
    xml = """<env:Envelope xmlns:env="http://schemas.xmlsoap.org/soap/envelope/">
      <env:Body><r:retrieveVatRatesRespMsg
       xmlns:r="urn:ec.europa.eu:taxud:tedb:services:v1:IVatRetrievalService"
       xmlns="urn:ec.europa.eu:taxud:tedb:services:v1:IVatRetrievalService:types">
        <additionalInformation><countries><country><isoCode>FR</isoCode>
          <cnCodeProvided>true</cnCodeProvided><cpaCodeProvided>false</cpaCodeProvided>
        </country></countries></additionalInformation>
        <vatRateResults><memberState>FR</memberState><type>STANDARD</type>
          <rate><type>DEFAULT</type><value>20</value></rate>
          <situationOn>2026-07-01</situationOn>
          <category><identifier>STANDARD</identifier><description>Standard</description></category>
        </vatRateResults>
      </r:retrieveVatRatesRespMsg></env:Body></env:Envelope>"""
    data = parse_tedb(xml.encode(), enforce_minimums=False)
    assert data.country_metadata == (("FR", True, False),)
    assert data.response_status(("FR",)) == (("FR", True, 1, True, False, True),)


def test_source_migration_registry_is_contiguous_and_checksummed():
    by_source = {}
    for migration in MIGRATIONS:
        by_source.setdefault(migration.source_schema, []).append(migration)
        assert len(migration.checksum) == 64
    assert set(by_source) == {"cldr", "ec_tedb", "geonames"}
    for source, migrations in by_source.items():
        assert [item.version for item in migrations] == list(
            range(2, latest_schema_version(source) + 1)
        )


def test_nlm_parser_keeps_rights_raw_documents_and_form_structure():
    payload = {
        "cdes": [{"tinyId": "c1", "version": "1", "nihEndorsed": True,
                  "designations": [{"designation": "Mood", "tags": ["Preferred Question Text"]}],
                  "definitions": [{"definition": "Mood score"}],
                  "valueDomain": {"datatype": "Number", "permissibleValues": []}}],
        "forms": [{"tinyId": "f1", "version": "2", "isCopyrighted": True,
                   "noRenderAllowed": True, "designations": [{"designation": "Assessment"}],
                   "formElements": [{"elementType": "question", "label": "Mood",
                                     "question": {"required": True, "datatype": "Number",
                                                  "cde": {"tinyId": "c1", "version": "1"}}}]}],
    }
    data = parse_nlm(json.dumps(payload).encode(), enforce_minimums=False)
    assert data.cdes[0][7:9] == ("Mood", "Mood score")
    assert data.forms[0][7:10] == (True, True, "Assessment")
    assert data.form_elements[0][1:9] == (
        "0", "", "question", "Mood", "c1", "1", "Number", True,
    )


def test_loinc_parser_keeps_terms_assessment_content_and_parts():
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        root = "Loinc_2.82"
        archive.writestr(f"{root}/LoincTable/Loinc.csv",
                         "LOINC_NUM,LONG_COMMON_NAME,COMPONENT,PROPERTY,TIME_ASPCT,SYSTEM,SCALE_TYP,METHOD_TYP,CLASS,STATUS,VersionLastChanged\n1234-5,Mood score,Mood,Score,Pt,^Patient,Qn,,SURVEY,ACTIVE,2.82\n")
        archive.writestr(f"{root}/AccessoryFiles/AnswerFile/AnswerList.csv",
                         "AnswerListId,AnswerStringId,SequenceNo,DisplayText,AnswerCode\nLL1,LA1,1,Never,0\n")
        archive.writestr(f"{root}/AccessoryFiles/AnswerFile/LoincAnswerListLink.csv",
                         "LoincNumber,AnswerListId,AnswerListLinkTypeName\n1234-5,LL1,Example\n")
        archive.writestr(f"{root}/AccessoryFiles/PanelsAndForms/PanelsAndForms.csv",
                         "PARENT_ID,LOINC_NUM,SEQUENCE,DISPLAY_NAME_FOR_FORM,ANSWER_ID\n,1234-5,1,Mood,LL1\n")
        archive.writestr(f"{root}/AccessoryFiles/PartFile/Part.csv",
                         "PartNumber,PartName,PartTypeName,Status\nLP1,Mood,COMPONENT,ACTIVE\n")
        archive.writestr(f"{root}/AccessoryFiles/PartFile/LoincPartLink_Primary.csv",
                         "LoincNumber,PartNumber,PartTypeName\n1234-5,LP1,COMPONENT\n")
    data = parse_loinc(target.getvalue(), enforce_minimums=False)
    assert data.terms[0][:3] == ("1234-5", "Mood score", "Mood")
    assert data.answers[0][:5] == ("LL1", "LA1", "1", "Never", "0")
    assert data.panels[0][:6] == (0, "", "1234-5", "1", "Mood", "LL1")
    assert data.parts[0][:4] == ("LP1", "Mood", "COMPONENT", "ACTIVE")


def test_who_parser_preserves_icd11_hierarchy_and_source_documents():
    payload = {"entities": [
        {"@id": "http://id.who.int/icd/release/11/test/mms", "title": {"@value": "MMS"},
         "child": ["http://id.who.int/icd/release/11/test/mms/1"]},
        {"@id": "http://id.who.int/icd/release/11/test/mms/1", "code": "1A00",
         "title": {"@value": "Cholera"},
         "parent": ["http://id.who.int/icd/release/11/test/mms"], "child": []},
    ]}
    data = parse_who(json.dumps(payload).encode(), enforce_minimums=False)
    by_code = {row[1]: row for row in data.entities}
    assert by_code["1A00"][2] == "Cholera"
    assert by_code["1A00"][6:8] == (1, True)


def test_wikidata_label_snapshot_is_bounded_complete_and_revisioned():
    payload = {
        "schema_version": 1,
        "property_ids": ["P50", "P162"],
        "requested_qids": ["Q42", "Q999", "Q111982801"],
        "entities": {
            "Q42": {"id": "Q42", "lastrevid": 123,
                    "labels": {"en": {"value": "Douglas Adams"}}},
            "Q999": {"id": "Q999", "missing": ""},
            "Q97251170": {
                "id": "Q97251170", "lastrevid": 456,
                "redirects": {"from": "Q111982801", "to": "Q97251170"},
                "labels": {"en": {"value": "Rajmohan's Wife"}},
            },
        },
    }
    data = parse_wikidata_labels(
        json.dumps(payload, sort_keys=True).encode(), minimum_resolution=0.6,
    )
    assert data.rows == (
        ("Q111982801", "Q97251170", "Rajmohan's Wife", "en", 456),
        ("Q42", "Q42", "Douglas Adams", "en", 123),
    )
    assert data.missing_qids == ("Q999",)
    assert data.counts() == {"entity_label": 2}

    payload["entities"]["Q42"]["id"] = "Q1000"
    try:
        parse_wikidata_labels(json.dumps(payload).encode(), minimum_resolution=0.5)
        raise AssertionError
    except ValueError as exc:
        assert "foreign or duplicate" in str(exc)


class _ReleaseCursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []
        self.rowcount = 1

    def execute(self, statement, params=None):
        self.calls.append((statement, params))

    def fetchone(self):
        return self.rows.pop(0)


def test_release_rollback_accepts_only_validated_retired_snapshots():
    cursor = _ReleaseCursor([("retired",), (1,)])
    assert activate_validated_release(cursor, "iana", "2026b+sha256:old")
    assert len(cursor.calls) == 5

    active = _ReleaseCursor([("active",)])
    assert not activate_validated_release(active, "iana", "2026c+sha256:current")
    assert len(active.calls) == 2

    for status in ("staged", "rejected"):
        try:
            activate_validated_release(_ReleaseCursor([(status,)]), "iana", "bad")
            raise AssertionError
        except ValueError:
            pass


def test_reference_grant_plan_is_registry_derived_and_least_scope():
    assert approved_reference_targets({"iana_country"}) == {
        "iana": ("country_code", "release"),
    }
    for datasets in ({"cldr_currency"}, {"missing"}):
        try:
            approved_reference_targets(datasets); raise AssertionError
        except ValueError:
            pass


def test_reference_grant_plan_includes_registered_related_relations():
    definition = REGISTRY["iana_country"]
    custom = replace(
        definition,
        storage=PostgresStorage(
            QualifiedRelation("iana", "country_code"),
            (QualifiedRelation("iana", "zone"),),
        ),
    )
    registry = {"iana_country": custom}
    assert approved_reference_targets({"iana_country"}, registry) == {
        "iana": ("country_code", "release", "zone"),
    }


def test_sync_connection_credentials_override_serving_credentials():
    env = {
        "KB_PG_HOST": "serve-db", "KB_PG_PORT": "5432", "KB_PG_DB": "world",
        "KB_PG_USER": "serve_reader", "KB_PG_PASSWORD": "serve-secret",
        "SYNC_PG_HOST": "sync-db", "SYNC_PG_PORT": "5433", "SYNC_PG_DB": "reference",
        "SYNC_PG_USER": "sync_writer", "SYNC_PG_PASSWORD": "sync-secret",
        "SYNC_PG_SSLMODE": "require",
    }
    with patch.dict(os.environ, env, clear=True):
        kwargs = _connection_kwargs()
    assert kwargs == {
        "host": "sync-db", "port": 5433, "dbname": "reference",
        "user": "sync_writer", "password": "sync-secret",
        "sslmode": "require", "connect_timeout": 30,
    }


def _person_facts():
    """Items as db/sync/sync_entity.py reads them, for the person tables' cases of 2026-12-03."""
    def item(classes, jobs, links, names, label=None):
        return {"classes": set(classes), "jobs": set(jobs), "links": links,
                "names": {n.casefold() for n in names}, "label": label}
    facts = {
        "Qcoach": item(["Q5"], ["Qfootballer"], 3, ["Steve Darby"], "Steve Darby"),
        "Qnamesake": item(["Q5"], ["Qbanker"], 1, ["Curtis Martin"], "Curtis Martin"),
        "Qrunner": item(["Q5"], ["Qfootballer"], 9, ["Curtis Martin"], "Curtis Martin"),
        "Qsinger": item(["Q5"], ["Qsong"], 120, ["Céline Dion", "Celine Dion"], "Céline Dion"),
        "Qsultan_person": item(["Q5"], [], 2, ["Sultan"], "Sultan"),
        "Qtitle": item(["Qrank"], [], 90, ["Sultan"], "sultan"),
        "Qpeel": item(["Q5"], ["Qpm"], 100, ["Robert Peel"], "Robert Peel"),
        "Qathlete": item(["Q5"], ["Qfootballer"], 40, ["Mark Webber"], None),
    }
    reach = {"Q5": {"Q5"}, "Qrank": {"Qrank"}, "Qfootballer": {"Qfootballer", "Qathlete_type"},
             "Qbanker": {"Qbanker"}, "Qsong": {"Qsong", "Qmusician_type"}, "Qpm": {"Qpm", "Qpolitician_type"}}
    tables = {"athlete": "Qathlete_type", "musician": "Qmusician_type", "politician": "Qpolitician_type", "human": "Q5"}
    return facts, reach, tables, {"athlete", "musician", "politician"}


def test_a_person_table_keeps_its_people_and_corrects_the_rest():
    """knowledgebase."politician" held fifteen football coaches, "athlete" Celine Dion and an obscure Curtis Martin
    reached by a column of running backs (2026-12-03). A coach moves to athlete; the namesake is replaced by what the
    cell most often names, the running back; the singer moves to musician; a person reached by the cell "Sultan",
    whose best-known bearer is the title, is removed; Robert Peel stays a politician, and in the musician table, which
    only the cell "2nd" (no name of his) had put him in, he is removed; a kept row with no name takes its item's label
    (Wikidata's mul names had left one empty)."""
    from db.sync.sync_entity import decide

    facts, reach, tables, jobs = _person_facts()
    bearers = {"Steve Darby": {"Qcoach"}, "Curtis Martin": {"Qnamesake", "Qrunner"}, "Celine Dion": {"Qsinger"},
               "Sultan": {"Qsultan_person", "Qtitle"}}
    plan, kept, unnamed = decide("politician", {"Qcoach": "Steve Darby", "Qpeel": "Robert Peel"},
                                 {"Qcoach": {"Steve Darby"}, "Qpeel": {"Robert Peel"}}, facts, bearers, reach, tables, jobs)
    assert plan["move"] == [("Qcoach", "Steve Darby", ["athlete"])] and plan["keep"] == [("Qpeel", "Robert Peel")]
    assert kept == {"Qpeel"} and unnamed == {}
    plan, _kept, _unnamed = decide("musician", {"Qpeel": "Robert Peel"}, {"Qpeel": {"2nd"}}, facts, bearers, reach,
                                   tables, jobs)
    assert plan["remove"] == [("Qpeel", "Robert Peel")] and not plan["move"] and not plan["replace"]
    rows = {"Qnamesake": "Curtis Martin", "Qsinger": "Céline Dion", "Qsultan_person": "Sultan", "Qathlete": None}
    written = {"Qnamesake": {"Curtis Martin"}, "Qsinger": {"Celine Dion"}, "Qsultan_person": {"Sultan"},
               "Qathlete": set()}
    plan, kept, unnamed = decide("athlete", rows, written, facts, bearers, reach, tables, jobs)
    assert plan["keep"] == [("Qathlete", None)] and unnamed == {} and kept == {"Qathlete"}
    assert plan["replace"] == [("Qnamesake", "Curtis Martin", "Qrunner", "Curtis Martin")]
    assert plan["move"] == [("Qsinger", "Celine Dion", ["musician"])]
    assert plan["remove"] == [("Qsultan_person", "Sultan")]
    facts["Qathlete"]["label"] = "Mark Webber"
    _plan, _kept, unnamed = decide("athlete", rows, written, facts, bearers, reach, tables, jobs)
    assert unnamed == {"Qathlete": "Mark Webber"}


def test_a_synced_row_with_no_label_takes_the_cell_that_named_it():
    """Wikidata writes Timbaland's one name in mul, not English: the fetch read no name and the row was written with
    none (2026-12-03). A fetch that finds no label names the row by the cell it was synced for."""
    from db.sync import sync_entity

    written = []

    class Cursor:
        def execute(self, sql, params=None):
            written.append((sql, params))
            self.result = [("musician",)] if "FROM knowledgebase.\"types\"" in sql else []

        def fetchone(self):
            return self.result[0] if self.result else None

        def fetchall(self):
            return [("qid",), ("name",)] if "information_schema.columns" in written[-1][0] else []

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

    with patch.object(sync_entity, "_pg", lambda: Connection()), patch.object(sync_entity, "discover", lambda qid: []), \
            patch.object(sync_entity, "fetch_one", lambda eqid, props: {"qid": eqid, "name": None}), \
            contextlib.redirect_stdout(io.StringIO()):
        sync_entity._PROPS_CACHE.clear()
        sync_entity.ensure_entity("Q179257", "Q639669", "Timbaland")
        insert = next(params for sql, params in written if sql.startswith('INSERT INTO knowledgebase."musician"'))
        assert insert == ["Q179257", "Timbaland"], insert
        assert "mul" in sync_entity.LABEL_LANGUAGES and "en" in sync_entity.LABEL_LANGUAGES
        # No label and no cell: an id is no name, so no row and no word are written.
        del written[:]
        try:
            sync_entity.ensure_entity("Q1", "Q639669")
            raise AssertionError("a row was named by its id")
        except ValueError:
            pass
        assert not any(sql.startswith("INSERT") for sql, _params in written), written


def test_a_registered_word_carries_its_own_key():
    """A row synced for the cell 'Selim i' was registered under that surface with the key of the row's name,
    'Bayezid II' (2026-12-03): a lookup by the cell's own key missed the word its surface spelled. A word's key is
    its surface's."""
    from db.sync import sync_entity

    written = []

    class Cursor:
        def execute(self, sql, params=None):
            written.append((sql, params))
            self.result = [("musician",)] if "FROM knowledgebase.\"types\"" in sql else []

        def fetchone(self):
            return self.result[0] if self.result else None

        def fetchall(self):
            return [("qid",), ("name",)] if "information_schema.columns" in written[-1][0] else []

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

    with patch.object(sync_entity, "_pg", lambda: Connection()), patch.object(sync_entity, "discover", lambda qid: []), \
            patch.object(sync_entity, "fetch_one", lambda eqid, props: {"qid": eqid, "name": "Selim I"}), \
            contextlib.redirect_stdout(io.StringIO()):
        sync_entity._PROPS_CACHE.clear()
        sync_entity.ensure_entity("Q134817", "Q639669", "Selim the Grim")
    word = next(params for sql, params in written if 'INTO knowledgebase."words"' in sql)
    assert word[:5] == ("Selim the Grim", "Selim I", "musician", "selimthegrim", "Q134817"), word


def _county(qid, name=None, **items):
    """One county as the query service binds it: ``items`` are its country, state, within (entity ids) and inception."""
    entity = "http://www.wikidata.org/entity/"
    binding = {"x": {"value": entity + qid}}
    if name is not None:
        binding["name"] = {"value": name}
    for key, value in items.items():
        binding[key] = {"value": value if key == "inception" else entity + value}
    return binding


def test_a_county_row_is_its_name_its_country_and_the_state_it_lies_in():
    """The administrative-entity table held one of the 3,228 US counties, so a column headed County joined the
    city table by the names counties share with cities (24 columns of the fresh dev workbooks, 2026-12-04).
    db/sync/sync_counties.py reads every county: its row is its label (an item with none is no row, and an id is no
    name), its country and the U.S. state among the entities it lies in (another entity only where none is a state),
    in the order of its id."""
    from db.sync import sync_counties

    found = [_county("Q487704", "Juneau", country="Q30", within="Q797"),
             _county("Q108618", "Harris County ", country="Q30", state="Q1439", within="Q16861", inception="1836-01-01T00:00:00Z"),
             _county("Q16861", "Q16861", country="Q30", within="Q99"),
             _county("Q500", country="Q30")]
    with patch.object(sync_counties, "wdqs", lambda query, **_how: found):
        rows = sync_counties.counties()
    assert rows == [{"qid": "Q108618", "name": "Harris County", "country": "Q30", "within": "Q1439", "inception": "1836-01-01T00:00:00Z"},
                    {"qid": "Q487704", "name": "Juneau", "country": "Q30", "within": "Q797", "inception": None}], rows
    for needed in ("wdt:P882", "wd:Q13360155", "wd:Q1188782", "wdt:P576"):      # a county's code, both classes, not dissolved
        assert needed in sync_counties.QUERY, needed


def test_the_county_sync_adds_the_counties_the_table_lacks_into_the_columns_it_has():
    """A dry run reads and writes nothing. ``--apply`` writes the counties the table does not hold, into the columns the
    table has (this one has none for the state), commits the rows, then registers their words; a row already there is
    left as it is, so a second run and a run after a stopped one write only what is missing."""
    import psycopg2.extras

    from db.sync import sync_counties

    counties = [{"qid": "Q108618", "name": "Harris County", "country": "Q30", "within": "Q1439", "inception": None},
                {"qid": "Q110412", "name": "Travis County", "country": "Q30", "within": "Q1439", "inception": None}]
    events = []

    class Cursor:
        def execute(self, sql, params=None):
            events.append(sql.split(" ", 1)[0])
            if "information_schema.columns" in sql:
                self.rows = [("qid",), ("name",), ("country",), ("inception",)]
            elif sql.startswith("SELECT qid"):
                self.rows = [("Q108618",)]
            else:
                self.rows = [(2, 2)]

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0]

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

        def commit(self):
            events.append("COMMIT")

        def close(self):
            events.append("CLOSE")

    def execute_values(_cursor, sql, rows):
        events.append(("INSERT", sql, rows))

    def register_words(_cursor, table):
        events.append(("WORDS", table))
        return 1

    def run(*arguments):
        del events[:]
        with patch.object(sync_counties, "counties", lambda: counties), patch.object(sync_counties, "connect", Connection), \
                patch.object(sync_counties, "register_words", register_words), \
                patch.object(psycopg2.extras, "execute_values", execute_values), \
                patch.object(sys, "argv", ["sync_counties", *arguments]), contextlib.redirect_stdout(io.StringIO()):
            assert sync_counties.main() == 0
        return list(events)

    assert run() == ["SELECT", "SELECT", "CLOSE"], events                       # the table's columns, its rows: no write
    applied = run("--apply")
    inserts = [event for event in applied if event[0] == "INSERT"]
    assert len(inserts) == 1 and inserts[0][2] == [["Q110412", "Travis County", "Q30", None]], inserts
    assert '("qid", "name", "country", "inception")' in inserts[0][1] and "ON CONFLICT (qid) DO NOTHING" in inserts[0][1]
    words = ("WORDS", "administrative territorial entity")
    assert applied.index(inserts[0]) < applied.index("COMMIT") < applied.index(words), applied   # the rows are kept first


def test_a_division_the_states_table_lacks_is_added_for_a_country_it_covers():
    """The states table held five of Australia's six states: a State column written QLD had no word to be, and "number
    of customers from US" on an entry list of Australian addresses could not be read by the state's country
    (2026-12-22). db/sync/sync_states.py adds the divisions Wikidata lists today for a country the table covers: one
    the table holds is left as it is, and so is one with no name, one of no class of administrative entity today
    (Lorraine, a region of France until 2015), and one whose name another row carries (the reader reaches a state's
    country by its name). A new row's level is its class the country's held divisions carry as theirs."""
    from db.sync import sync_states

    held = [{"qid": "Q36687", "name": "Victoria", "country_qid": "Q408", "country": "Australia", "level": "state of Australia"},
            {"qid": "Q3224", "name": "New South Wales", "country_qid": "Q408", "country": "Australia", "level": "state of Australia"},
            {"qid": "Q22", "name": "Scotland", "country_qid": "Q145", "country": "United Kingdom",
             "level": "constituent country of the United Kingdom"}]
    found = [{"qid": qid, "country_qid": country, "population": population, "capital_qid": None}
             for qid, country, population in (("Q21", "Q145", 57106398), ("Q1137", "Q142", 2345197), ("Q3224", "Q408", 8414000),
                                              ("Q36074", "Q408", 5618800), ("Q900001", "Q408", None), ("Q900002", "Q145", 7))]
    kinds = {"Q36687": {"Q5852411"}, "Q3224": {"Q5852411"}, "Q22": {"Q6256", "Q3336843"}, "Q21": {"Q6256", "Q3336843"},
             "Q36074": {"Q5852411"}, "Q900001": {"Q5852411"}, "Q900002": {"Q3336843"}}
    names = {"Q21": "England", "Q1137": "Lorraine", "Q36074": "Queensland ", "Q900001": None, "Q900002": "victoria"}
    class_names = {"Q5852411": "state of Australia", "Q6256": "country", "Q3336843": "constituent country of the United Kingdom"}
    add, left = sync_states.missing(held, found, kinds, names, class_names)
    assert add == [{"qid": "Q21", "name": "England", "country_qid": "Q145", "country": "United Kingdom",
                    "level": "constituent country of the United Kingdom", "population": 57106398, "capital_qid": None},
                   {"qid": "Q36074", "name": "Queensland", "country_qid": "Q408", "country": "Australia",
                    "level": "state of Australia", "population": 5618800, "capital_qid": None}], add
    assert {row["qid"]: row["why"] for row in left} == {"Q1137": "of no class of administrative entity today",
                                                        "Q900001": "no name", "Q900002": "its name is another row's"}, left
    # the reads: a country's list today (no ended or deprecated statement, no dissolved item), a class of today's
    for needed in ("p:P150", "pq:P582", "wdt:P576", "wikibase:DeprecatedRank"):
        assert needed in sync_states.DIVISIONS, needed
    for needed in ("p:P31", "pq:P582", "wdt:P279* wd:Q56061", "wikibase:DeprecatedRank"):
        assert needed in sync_states.CLASSES, needed
    entity = "http://www.wikidata.org/entity/"
    bound = [{"x": {"value": entity + "Q36074"}, "c": {"value": entity + "Q408"}, "population": {"value": "5618800"}},
             {"x": {"value": entity + "Q176"}, "c": {"value": entity + "Q16"}, "capital": {"value": entity + "Q2145"}}]
    with patch.object(sync_states, "wdqs", lambda query, **_how: bound):
        assert sync_states.listed(["Q16", "Q408"]) == [
            {"qid": "Q176", "country_qid": "Q16", "population": None, "capital_qid": "Q2145"},
            {"qid": "Q36074", "country_qid": "Q408", "population": 5618800, "capital_qid": None}]


def test_the_states_sync_writes_a_division_where_a_rebuild_would_write_it():
    """A dry run reads the staging table and writes nothing. ``--apply`` writes each new division to public.admin,
    knowledgebase."States", knowledgebase."u_s_state" (its country's and continent's ids) and its word (type state,
    keyed by its id, the States row as props), as build_world, build_u_s_state and build_words write one from its
    staging row; a table that already holds the division takes nothing, so a run after a stopped one finishes it."""
    import psycopg2.extras

    from db.sync import sync_states

    add = [{"qid": "Q36074", "name": "Queensland", "country_qid": "Q408", "country": "Australia",
            "level": "state of Australia", "population": 5618800, "capital_qid": "Q34932"},
           {"qid": "Q176", "name": "Quebec", "country_qid": "Q16", "country": "Canada",
            "level": "province of Canada", "population": 8501833, "capital_qid": None}]
    events = []

    class Cursor:
        rowcount = 2

        def execute(self, sql, params=None):
            events.append(sql.split(" ", 1)[0])
            self.rows = ([("Q36687", "Victoria", "Q408", "Australia", "state of Australia")] if "FROM public.admin" in sql else
                         [("quebec",)] if 'FROM knowledgebase."States"' in sql else
                         [("Q408", "Q55643"), ("Q16", "Q49")] if 'FROM knowledgebase."country"' in sql else
                         [("Q176",)] if 'FROM knowledgebase."words"' in sql else [])

        def fetchall(self):
            return self.rows

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            events.append("COMMIT")

        def close(self):
            events.append("CLOSE")

    def execute_values(_cursor, sql, rows):
        events.append(("INSERT", sql, [tuple(row) for row in rows]))

    def run(*arguments, rows=add):
        del events[:]
        with patch.object(sync_states, "read", lambda held: (rows, [])), patch.object(sync_states, "connect", Connection), \
                patch.object(psycopg2.extras, "execute_values", execute_values), \
                patch.object(sys, "argv", ["sync_states", *arguments]), contextlib.redirect_stdout(io.StringIO()):
            assert sync_states.main() == 0
        return list(events)

    assert run() == ["SELECT", "CLOSE"], events                                 # the staging rows: no write
    assert run("--apply", rows=[]) == ["SELECT", "CLOSE"], events               # nothing to add: no write
    applied = run("--apply")
    inserts = {event[1].split("(")[0].replace("INSERT INTO ", "").strip(): event for event in applied if event[0] == "INSERT"}
    assert list(inserts) == ["public.admin", 'knowledgebase."States"', 'knowledgebase."u_s_state"', 'knowledgebase."words"'], list(inserts)
    assert inserts["public.admin"][2] == [("Q36074", "Queensland", "Q408", "Australia", None, "state of Australia", 5618800, "Q34932"),
                                          ("Q176", "Quebec", "Q16", "Canada", None, "province of Canada", 8501833, None)]
    assert "ON CONFLICT (qid) DO NOTHING" in inserts["public.admin"][1] and "ON CONFLICT (qid) DO NOTHING" in inserts['knowledgebase."u_s_state"'][1]
    states = inserts['knowledgebase."States"'][2]                               # Quebec's row is there already
    assert [row[:4] for row in states] == [("Queensland", "Australia", 5618800, "state of Australia")] and states[0][5] == sync_states.SOURCE
    assert inserts['knowledgebase."u_s_state"'][2] == [("Q36074", "Queensland", "Q408", "Q55643"), ("Q176", "Quebec", "Q16", "Q49")]
    (word,) = inserts['knowledgebase."words"'][2]                               # Quebec's word is there already
    assert (word[0], word[1], word[2], word[4], word[5], word[6], word[7]) == (
        "Queensland", "Queensland", "state", "queensland", "Q36074", "Australia", True), word
    assert word[3].adapted["level"] == "state of Australia" and word[3].adapted["population"] == 5618800
    # the staging read's connection is closed before Wikidata is read; the four writes are one transaction
    assert applied[:2] == ["SELECT", "CLOSE"] and applied[-2:] == ["COMMIT", "CLOSE"] and applied.count("COMMIT") == 1, applied
    assert applied.index(inserts['knowledgebase."words"']) < applied.index("COMMIT"), applied


def test_an_item_is_named_in_english_then_the_language_neutral_label_never_by_its_id():
    """Wikidata keeps a name every language writes alike under ``mul`` and drops the English copy. The settlement sync
    read English alone and stored the id the label service binds for an item without one: 25,676 of 200,886
    settlements, Bradford (Q22905) among them, were named by their id, and 12,003 carried their administrative
    entity's id as its name (2026-12-03). A label is read in English, then mul; an id is never a name; a settlement
    neither names takes the name most of its languages write, in Latin script where any does; one no language names
    is no row."""
    from db.sync import sync_wikidata as sw

    assert sw.name_of({"en": "Bradford", "mul": "Bradford City"}) == "Bradford"
    assert sw.name_of({"mul": "Bradford", "ru": "Брэдфорд"}) == "Bradford"
    assert sw.name_of({"en-gb": "Hull", "ru": "Халл"}) == "Hull"
    assert sw.name_of({"ru": "Старые Турдаки", "de": "Staryje Turdaki", "nl": "Staryje Turdaki", "fr": "Starye Tourdaki"}) \
        == "Staryje Turdaki"
    assert sw.name_of({"ru": "Ивановка", "uk": "Іванівка", "tt": "Ивановка"}) == "Ивановка"
    assert sw.name_of({"ceb": "Ivanovka", "sv": "Iwanowka"}) == "Ivanovka"          # a tie: the first language
    # a label that carries a page title's bracketed qualifier is passed over while another carries none
    assert sw.name_of({"ca": "Volodino (Tomsk)", "ce": "Володино", "nb": "Volodino"}) == "Volodino"
    assert sw.name_of({"ceb": "Huangcun (kapital sa baranggay)", "gan": "黄村镇", "ja": "黄村鎮", "wuu": "黄村镇"}) == "黄村镇"
    assert sw.name_of({"te": "చెన్నారం (కోస్గి)"}) == "చెన్నారం (కోస్గి)"
    assert sw.name_of({}) is None
    for template in (sw.COUNTRY_Q, sw.CURRENCY_Q, sw.ELEMENT_Q, sw.SETTLE_TMPL, sw.SETTLE_C_TMPL):
        assert 'wikibase:language "en,mul"' in sw._query(template), template
    assert "Kingdom of the Netherlands" not in sw.NAME_FIX            # it took the name of the Netherlands' own row

    entity = "http://www.wikidata.org/entity/"

    def binding(qid, label, admin, admin_label):
        return {"s": {"value": entity + qid}, "sLabel": {"value": label}, "pop": {"value": "293277"},
                "country": {"value": entity + "Q145"}, "countryLabel": {"value": "United Kingdom"},
                "admin": {"value": entity + admin}, "adminLabel": {"value": admin_label}}

    rows = sw.settlements_from([binding("Q22905", "Q22905", "Q163", "Q163"), binding("Q84", "London", "Q23306", "Greater London"),
                                binding("Q999", "Q999", "Q23306", "Greater London")], set())
    assert [(r["qid"], r["name"], r["admin"]) for r in rows] == [
        ("Q22905", None, None), ("Q84", "London", "Greater London"), ("Q999", None, "Greater London")], rows
    asked = []

    def labels_of(qids):
        asked.append(sorted(qids))
        return {"Q22905": {"mul": "Bradford", "ru": "Брэдфорд"}, "Q163": {"de": "Yorkshire", "fr": "Yorkshire", "ru": "Йоркшир"},
                "Q999": {}}

    with patch.object(sw, "labels_of", labels_of):
        named = sw.name_rows(rows)
        assert sw.name_rows([dict(named[1])]) == [named[1]]                 # every row named: Wikidata is not asked
    assert asked == [["Q163", "Q22905", "Q999"]], asked
    assert [(r["qid"], r["name"], r["admin"]) for r in named] == [
        ("Q22905", "Bradford", "Yorkshire"), ("Q84", "London", "Greater London")], named


def test_a_name_in_no_latin_script_keeps_its_own_key():
    """The key kept Latin letters and digits alone, so every name in another script had the empty key: none was found
    by its key, and any two counted as one name spelled otherwise (53 stored words, 2026-12-03). Such a name keeps
    its own letters; every other key stands as it was. The sync's and the engine's copies of the key agree."""
    from db.sync._normalize import normalize_surface as sync_key
    from engine.embeddings import normalize_surface as engine_key, same_name

    for written, key in (("The U.S.", "us"), ("New York", "newyork"), ("São Paulo", "sopaulo"), ("Charité", "charit"),
                         ("Москва", "москва"), ("МОСКВА", "москва"), ("東京", "東京"), ("Москва 2", "2"), ("—", ""), (None, "")):
        assert sync_key(written) == engine_key(written) == key, (written, engine_key(written))
    assert same_name("МОСКВА", "Москва") and same_name("U.S.A.", "usa")
    assert not same_name("Москва", "Казань") and not same_name("—", "…") and not same_name("", "")


def test_city_words_follow_the_cities_table():
    """The city words are brought in line with "Cities" without a rebuild: a city renamed in staging (Bradford, stored
    as 'Q22905') has its name word renamed and its other words pointed at the new name; of two cities alike in name,
    country and population, both words carried one qid and the other city had no word (207 cities): the second
    name word goes and the wordless city gains its own; a copy the request-time fill left with no country or
    population goes; a word of no city goes; a city whose words stand is not written."""
    from db.sync.build_words import city_changes

    def row(qid, name, country, population, primary):
        return name, {"qid": qid, "name": name, "country": country, "population": population, "is_primary": primary}

    cities = dict([("Q22905", row("Q22905", "Bradford", "United Kingdom", 293277, 1)),
                   ("QA", row("QA", "Arlington", "United States", 46308, 1)),
                   ("QB", row("QB", "Arlington", "United States", 46308, 1)),
                   ("Q1156", row("Q1156", "Mumbai", "India", 15414288, 1)),
                   ("Qtown", row("Qtown", "Bradford", "United States", 8000, 0))])
    name = lambda country, population, primary, named: {"name": named, "country": country, "population": population,
                                                        "is_primary": primary}
    stored = [
        (1, "Q22905", "Q22905", "Q22905", "United Kingdom", True, name("United Kingdom", 293277, 1, "Q22905")),
        (2, "Bradford, Yorkshire", "Q22905", "Q22905", "United Kingdom", True,
         {"country": "United Kingdom", "population": 293277, "alias_of": "Q22905"}),
        (3, "Arlington", "Arlington", "QA", "United States", True, name("United States", 46308, 1, "Arlington")),
        (4, "Arlington", "Arlington", "QA", "United States", True, name("United States", 46308, 1, "Arlington")),
        (5, "Mumbai", "Mumbai", "Q1156", "India", True, name("India", 15414288, 1, "Mumbai")),
        (6, "Bombay", "Mumbai", "Q1156", "India", True, {"country": "India", "population": 15414288, "alias_of": "Mumbai"}),
        (7, "Mumbai", "Mumbai", "Q1156", None, None, None),
        (8, "Atlantis", "Atlantis", "Qgone", "Greece", True, name("Greece", 1, 1, "Atlantis")),
        (9, "Bradford", "Bradford", "Qtown", "United States", True, name("United States", 8000, 1, "Bradford")),
    ]
    drop, rename, rekey, add = city_changes(cities, stored)
    assert sorted(drop) == [4, 7, 8], drop
    assert rename == [(1, "Bradford", cities["Q22905"][1])], rename
    assert rekey == [(2, "Bradford", "United Kingdom", True, {"country": "United Kingdom", "population": 293277, "alias_of": "Bradford"}),
                     (9, "Bradford", "United States", False, cities["Qtown"][1])], rekey
    assert add == [("Arlington", cities["QB"][1])], add
    settled = [(1, "Bradford", "Bradford", "Q22905", "United Kingdom", True, cities["Q22905"][1]),
               (2, "Bradford, Yorkshire", "Bradford", "Q22905", "United Kingdom", True, rekey[0][4]),
               (3, "Arlington", "Arlington", "QA", "United States", True, cities["QA"][1]),
               (10, "Arlington", "Arlington", "QB", "United States", True, cities["QB"][1]),
               (5, "Mumbai", "Mumbai", "Q1156", "India", True, cities["Q1156"][1]),
               (6, "Bombay", "Mumbai", "Q1156", "India", True, stored[5][6]),
               (9, "Bradford", "Bradford", "Qtown", "United States", False, cities["Qtown"][1])]
    assert city_changes(cities, settled) == ([], [], [], []), city_changes(cities, settled)


def test_a_name_is_its_own_countrys_before_it_is_anothers_alias():
    """'Denmark' is the name of Denmark and an alias of the Kingdom of Denmark. Stored as both, the key named two
    countries and the question reader passed it over as ambiguous (so 'Congo', 'Bosnia'; 2026-12-03). An alias that
    is another country's own name is not registered; every other alias is."""
    from db.sync import build_words

    class Cursor:
        def execute(self, sql, params=None):
            pass

        def fetchall(self):
            return [("Q35", "Denmark"), ("Q756617", "Kingdom of Denmark"), ("Q55", "Netherlands")]

    entity = "http://www.wikidata.org/entity/"
    aliases = [("Q756617", "Denmark"), ("Q756617", "Danish Realm"), ("Q35", "Danmark"), ("Q55", "Holland"), ("Q55", "the Netherlands")]
    with patch.object(build_words, "wdqs", lambda query, **kw: [{"c": {"value": entity + qid}, "alias": {"value": alias}}
                                                              for qid, alias in aliases]):
        rows = build_words.country_altlabel_rows(Cursor())
    assert [(alias, name) for alias, name, _type, _props in rows] == [
        ("Danish Realm", "Kingdom of Denmark"), ("Danmark", "Denmark"), ("Holland", "Netherlands"),
        ("the Netherlands", "Netherlands")], rows


def test_world_tables_are_replaced_in_one_transaction():
    """The world tables were truncated and committed empty before their rows were written, so a question asked during a
    rebuild read no city (through 2026-12-03). A rebuild deletes and refills each table in one transaction, the tables
    named alone, and writes nothing when a statement fails."""
    from db.sync import build_world

    class Cursor:
        def __init__(self, log, fail):
            self.log, self.fail = log, fail

        def execute(self, sql, params=None):
            sql = " ".join(sql.split())
            if self.fail and self.fail in sql:
                raise RuntimeError("no such table")
            self.log.append(sql[:60])

        def executemany(self, sql, rows):
            self.log.append(" ".join(sql.split())[:60])

        def fetchone(self):
            return (7,)

        def fetchall(self):
            return []

    class Connection:
        def __init__(self, fail=None):
            self.log, self.fail = [], fail

        def cursor(self):
            return Cursor(self.log, self.fail)

        def commit(self):
            self.log.append("COMMIT")

        def rollback(self):
            self.log.append("ROLLBACK")

    cn = Connection()
    assert build_world.rebuild(cn, ["Places", "Cities"]) == {"Cities": 7, "Places": 7}
    assert cn.log.count("COMMIT") == 1 and cn.log[-1] == "COMMIT" and not any("TRUNCATE" in sql for sql in cn.log), cn.log
    assert [sql.split(" (")[0] for sql in cn.log if sql.startswith(("DELETE", "INSERT"))] == [
        'DELETE FROM knowledgebase."Cities"', 'INSERT INTO knowledgebase."Cities"',
        'DELETE FROM knowledgebase."Places"', 'INSERT INTO knowledgebase."Places"', 'INSERT INTO knowledgebase."Places"'], cn.log
    assert "s.qid" in build_world.POP_PLACES_CITIES.split("ORDER BY")[1]         # of two as populous, one, always the same
    whole = Connection()
    assert list(build_world.rebuild(whole)) == list(build_world.FILL)
    failing = Connection(fail='"States"')
    try:
        build_world.rebuild(failing)
        raise AssertionError("a failed rebuild was committed")
    except RuntimeError:
        pass
    assert failing.log[-1] == "ROLLBACK" and "COMMIT" not in failing.log, failing.log


TESTS = [
    test_a_person_table_keeps_its_people_and_corrects_the_rest,
    test_a_synced_row_with_no_label_takes_the_cell_that_named_it,
    test_a_registered_word_carries_its_own_key,
    test_a_county_row_is_its_name_its_country_and_the_state_it_lies_in,
    test_the_county_sync_adds_the_counties_the_table_lacks_into_the_columns_it_has,
    test_a_division_the_states_table_lacks_is_added_for_a_country_it_covers,
    test_the_states_sync_writes_a_division_where_a_rebuild_would_write_it,
    test_an_item_is_named_in_english_then_the_language_neutral_label_never_by_its_id,
    test_a_name_in_no_latin_script_keeps_its_own_key,
    test_city_words_follow_the_cities_table,
    test_a_name_is_its_own_countrys_before_it_is_anothers_alias,
    test_world_tables_are_replaced_in_one_transaction,
    test_source_downloads_require_absolute_https_urls,
    test_iana_parser_preserves_source_boundaries,
    test_iana_parser_rejects_unknown_zone,
    test_cldr_parser_keeps_codes_displays_temporal_rows_and_units_separate,
    test_cldr_validation_rejects_duplicate_semantic_keys,
    test_ecb_parser_expands_non_missing_rates_only,
    test_exchange_rate_builder_uses_the_active_release_ledger,
    test_exchange_rate_builder_upgrades_bootstrap_spine_before_insert,
    test_exchange_rate_builder_carries_active_series_past_build_day,
    test_rebuilding_a_stale_feed_does_not_make_its_rates_current,
    test_wikipedia_build_never_drops_a_leaf_named_by_its_own_exact_label,
    test_wikipedia_build_preserves_an_existing_alias_table,
    test_wikipedia_build_disambiguates_a_label_owned_by_another_leafs_mirror,
    test_wikipedia_build_quotes_labels_and_preserves_disambiguation_suffix,
    test_cdc_parser_preserves_hierarchy_and_metadata,
    test_libphonenumber_parser_uses_calling_code_for_non_geographic_keys,
    test_geonames_parser_preserves_source_rows_and_scope,
    test_nager_parser_keeps_subdivision_and_type_relations,
    test_tedb_parser_preserves_rate_category_and_codes,
    test_tedb_parser_distinguishes_optional_metadata_from_absence,
    test_source_migration_registry_is_contiguous_and_checksummed,
    test_nlm_parser_keeps_rights_raw_documents_and_form_structure,
    test_loinc_parser_keeps_terms_assessment_content_and_parts,
    test_who_parser_preserves_icd11_hierarchy_and_source_documents,
    test_wikidata_label_snapshot_is_bounded_complete_and_revisioned,
    test_release_rollback_accepts_only_validated_retired_snapshots,
    test_reference_grant_plan_is_registry_derived_and_least_scope,
    test_reference_grant_plan_includes_registered_related_relations,
    test_sync_connection_credentials_override_serving_credentials,
]


def main():
    failed = []
    for test in TESTS:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed.append(test.__name__)
            print(f"  FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nsource sync: {len(TESTS) - len(failed)} passed, {len(failed)} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
