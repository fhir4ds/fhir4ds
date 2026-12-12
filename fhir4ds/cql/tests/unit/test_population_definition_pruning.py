"""Population projection can skip wrapping unrequested definitions."""

import pytest

from fhir4ds import create_connection
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator


def test_population_wraps_forward_dependencies_and_explicit_outputs(monkeypatch):
    library = parse_cql(
        """library Test version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Population": "Forwarded"
define "Request Separately": 7
define "Forwarded": "Result"
define "Result": 5
"""
    )
    translator = CQLToSQLTranslator()
    wrapped = []
    original = translator._build_definition_cte_with_patient_id

    def track(name, expr, existing_ctes):
        wrapped.append(name)
        return original(name, expr, existing_ctes)

    monkeypatch.setattr(translator, "_build_definition_cte_with_patient_id", track)
    sql = translator.translate_library_to_population_sql(
        library, output_columns={"Selected": "Population"}
    )
    assert wrapped == ["Result", "Forwarded", "Population"]
    with create_connection() as con:
        con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
        con.execute("INSERT INTO resources VALUES ('p', 'Patient', '{\"resourceType\":\"Patient\",\"id\":\"p\"}', 'p')")
        assert con.execute(sql).fetchall() == [("p", 5)]

        wrapped.clear()
        sql = translator.translate_library_to_population_sql(
            library, output_columns={"Selected": "Population", "Extra": "Request Separately"}
        )
        assert "Request Separately" in wrapped
        assert con.execute(sql).fetchall() == [("p", 5, 7)]

    with pytest.raises(ValueError, match="Unknown definition"):
        translator.translate_library_to_population_sql(
            library, output_columns={"Selected": "Missing"}
        )


@pytest.mark.parametrize("audit_mode, outputs", [(False, None), (True, {"Selected": "Population"})])
def test_population_retains_full_wrapping_for_all_outputs_or_audit(audit_mode, outputs, monkeypatch):
    library = parse_cql("library Test\ncontext Patient\ndefine Population: true\ndefine Extra: 7")
    translator = CQLToSQLTranslator(audit_mode=audit_mode)
    original = translator._build_definition_cte_with_patient_id
    wrapped = set()

    def track(name, expr, existing_ctes):
        wrapped.add(name)
        return original(name, expr, existing_ctes)

    monkeypatch.setattr(translator, "_build_definition_cte_with_patient_id", track)
    translator.translate_library_to_population_sql(library, output_columns=outputs)
    assert wrapped == {"Population", "Extra"}
