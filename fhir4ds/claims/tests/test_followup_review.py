"""Regression cases from the PR 120 follow-up review."""
import json
from pathlib import Path

import duckdb
import pytest

from fhir4ds.claims import cli
from fhir4ds.claims.convert import convert_tables, resolve_claim_type, CBB_PROFILES, DEFAULT_CODE_SYSTEMS
from fhir4ds.claims.mapping import mapping_from_dict
from fhir4ds.claims.sources import PostgresProvider, ProviderError
from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader
from .fixtures import mapping_dict, normalized, write_csvs
from .test_cli_incremental_deliveries import _delivery, _convert
from fhir4ds.cli.main import main


def test_partial_redelivery_rejected(tmp_path):
    source = write_csvs(tmp_path / 'csv')
    raw = mapping_dict({'type': 'csv', 'tables': source})
    first = tmp_path / 'first.json'
    first.write_text(json.dumps(raw))
    db = tmp_path / 'claims.db'
    out = tmp_path / 'out'
    assert _convert(first, out, db) == 0
    prior = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    raw['delivery_id'] = 'second'
    raw['tables'] = {'medical_header': raw['tables']['medical_header']}
    raw['source']['tables'] = {'medical_header': source['medical_header']}
    first.write_text(json.dumps(raw))
    assert _convert(first, out, db) == 2
    assert {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()} == prior


def test_existing_state_reconciles_external_load(tmp_path):
    db = tmp_path / 'claims.db'
    for delivery, rows, target in [('one', ['C1,B1,professional,1,0,P,50'], db),
                                   ('two', ['C1,B1,professional,2,1,P,50'], None)]:
        assert _convert(_delivery(tmp_path / delivery, delivery, rows), tmp_path / (delivery + '-out'), target) == 0
    with duckdb.connect(str(db)) as con:
        loader = FHIRDataLoader(con)
        for p in (tmp_path / 'two-out').glob('*.ndjson'):
            loader.load_ndjson(p)
    assert main(["claims", "status", "--db", str(db)]) == 1
    third = _delivery(tmp_path / 'three', 'three', ['C2,B2,professional,1,0,P,50'])
    assert _convert(third, tmp_path / 'three-out', db) == 0
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute('select claim_id,version,status from claims_active_state order by 1').fetchall() == [('C1','2','cancelled'),('C2','1','active')]


def test_publication_rollback_after_replacement(tmp_path, monkeypatch):
    out = tmp_path / 'out'
    db = tmp_path / 'claims.db'
    first = _delivery(tmp_path / 'first', 'first', ['C1,B1,professional,1,0,P,50'])
    second = _delivery(tmp_path / 'second', 'second', ['C2,B2,professional,1,0,P,50'])
    assert _convert(first, out, db) == 0
    prior = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    replace = cli.os.replace
    failed = False
    def inject(source, target):
        nonlocal failed
        if not failed and Path(target) == out / 'ExplanationOfBenefit.ndjson':
            failed = True
            raise OSError('injected failure')
        return replace(source, target)
    monkeypatch.setattr(cli.os, 'replace', inject)
    assert _convert(second, out, db) == 1
    assert failed
    assert {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()} == prior
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute('select claim_id from claims_active_state').fetchall() == [('C1',)]


def test_eligibility_only_mapping(tmp_path):
    source = write_csvs(tmp_path / 'csv')
    raw = mapping_dict({'type':'csv','tables':{'eligibility':source['eligibility']}})
    raw['tables'] = {'eligibility':raw['tables']['eligibility']}
    path = tmp_path / 'mapping.json'
    path.write_text(json.dumps(raw))
    out = tmp_path / 'out'
    assert _convert(path, out, tmp_path / 'claims.db') == 0
    assert (out / 'Coverage.ndjson').exists()
    assert not (out / 'ExplanationOfBenefit.ndjson').exists()


def test_profile_and_hcpcs():
    raw = mapping_dict({'type':'duckdb','tables':{}})
    raw['claim_type_bindings']['71'] = 'outpatient-institutional'
    coding, profile = resolve_claim_type('71', mapping_from_dict(raw))
    assert coding['code'] == 'institutional'
    assert CBB_PROFILES[profile].endswith('Outpatient-Institutional')
    system = 'http://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets'
    assert DEFAULT_CODE_SYSTEMS['hcpcs']['system'] == system
    rows = normalized()
    rows['medical_line'][0].update(code='S2118', code_system='hcpcs')
    result = convert_tables(rows, mapping_from_dict(raw))
    item = next(item for resource in result.resources if resource['resourceType'] == 'ExplanationOfBenefit'
                for item in resource.get('item', []) if any(c['code'] == 'S2118' for c in item['productOrService']['coding']))
    from fhir4ds.cql.duckdb.udf.valueset import codingMatches
    import fhir4ds
    encoded = json.dumps(item)
    assert codingMatches(encoded, 'productOrService', system, 'S2118') is True
    with fhir4ds.create_connection() as con:
        assert con.execute('SELECT coding_matches(?, ?, ?, ?)', [encoded, 'productOrService', system, 'S2118']).fetchone()[0] is True


def test_payer_conflict_order_independent():
    rows = normalized()
    rows['payer'] = []
    rows['eligibility'] = [dict(rows['eligibility'][0], payer_name='First'), dict(rows['eligibility'][0], payer_name='Second', plan_id='other')]
    mapping = mapping_from_dict(mapping_dict({'type':'duckdb','tables':{}}))
    first = convert_tables(rows, mapping)
    rows['eligibility'].reverse()
    second = convert_tables(rows, mapping)
    assert first.resources == second.resources
    assert any(f.rule == 'claims.payer-name-conflict' for f in first.findings)


def test_provider_rejects_other_connection():
    class Connection:
        def execute(self, sql, parameters=None):
            return self
        def fetchall(self):
            return []
    provider = PostgresProvider('dbname=test', {'payer':'payer'})
    first, second = Connection(), Connection()
    provider.attach(first)
    with pytest.raises(ProviderError, match='another connection'):
        provider.attach(second)
    with pytest.raises(ProviderError, match='does not own'):
        provider.detach(second)
    provider.detach(first)
    provider.attach(second)


def test_output_cannot_alias_input_database_or_source(tmp_path):
    mapping = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    out.mkdir()
    db = out / "Patient.ndjson"
    assert _convert(mapping, out, db) == 2
    assert not db.exists()
    raw = json.loads(mapping.read_text())
    source = Path(raw["source"]["tables"]["medical_header"])
    alias = out / "Patient.ndjson"
    alias.hardlink_to(source)
    before = source.read_bytes()
    assert _convert(mapping, out) == 2  # an output aliasing an input is invalid input
    assert source.read_bytes() == before


def test_mapped_empty_child_table_is_authoritative(tmp_path):
    source = write_csvs(tmp_path / "csv")
    raw = mapping_dict({"type": "csv", "tables": source})
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(raw))
    db = tmp_path / "claims.db"
    assert _convert(mapping, tmp_path / "first", db) == 0
    child = Path(source["diagnosis"])
    child.write_text(child.read_text().splitlines()[0] + "\n")
    raw["delivery_id"] = "second"
    mapping.write_text(json.dumps(raw))
    assert _convert(mapping, tmp_path / "second", db) == 0
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("select count(*) from resources where resourceType='ExplanationOfBenefit' and json_array_length(resource, '$.diagnosis') > 0").fetchone()[0] == 0
