import csv
import json
import zipfile
from pathlib import Path

import pytest

from querysaas.fbdi_package import (
    FUSION_RELEASE_SQL,
    FbdiCsvInput,
    FbdiPackageError,
    build_fbdi_package_from_csvs,
    build_fbdi_sample_package,
    detect_fusion_release,
    inspect_fbdi_package,
)


def _catalog(path: Path, status="READY") -> Path:
    document = {
        "schema_version": "5.1-single-file-value-preservation-validated",
        "process": {"name": "Generic Test", "release": "26B"},
        "files": [{
            "csv_file_name": "OracleRequired.csv",
            "interface_table": "TEST_INTERFACE",
            "columns": [
                {"interface_column": "A", "csv_position": 1, "csv_exported": True},
                {"interface_column": "B", "csv_position": 2, "csv_exported": True},
            ],
            "sample_projection": {
                "status": status,
                "reasons": [] if status == "READY" else ["test block"],
                "rows": [{"source_workbook_row": 7, "values": ["x", "y"]}],
                "row_audits": [{
                    "source_workbook_row": 7,
                    "populated_source_values": 2,
                    "projected_nonblank_values": 2,
                    "discarded_source_positions": [],
                    "collision_source_positions": [],
                    "value_preservation_percent": 100.0,
                    "lineage": [
                        {
                            "physical_interface_column": "A",
                            "csv_position": 1,
                            "projected_value": "x",
                        },
                        {
                            "physical_interface_column": "B",
                            "csv_position": 2,
                            "projected_value": "y",
                        },
                    ],
                }] if status == "READY" else [],
            },
        }],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_detect_fusion_release_and_cache():
    class Connection:
        calls = 0
        def execute_fusion_query(self, sql):
            self.calls += 1
            assert sql == FUSION_RELEASE_SQL
            return [{"EXTERNAL_VERSION": "11.13.26.04.0", "NAME": "26B"}]
    connection = Connection()
    assert detect_fusion_release(connection).name == "26B"
    assert detect_fusion_release(connection).external_version == "11.13.26.04.0"
    assert connection.calls == 1


def test_user_csv_skip_leading_rows_and_internal_rename(tmp_path):
    catalog = _catalog(tmp_path / "process.json")
    source = tmp_path / "GL Interface.2.csv"
    source.write_text("comment one\ncomment two\nA,B\n1,2\n", encoding="utf-8")
    package = tmp_path / "upload.zip"
    audit = tmp_path / "audit.json"
    result = build_fbdi_package_from_csvs(
        catalog,
        [FbdiCsvInput(str(source), target_csv_name="OracleRequired.csv", rows_to_skip=3)],
        package,
        fusion_release="26B",
        strict_release=True,
        audit_path=audit,
    )
    assert result.release_compatibility == "MATCH"
    assert result.members[0].source_name == "GL Interface.2.csv"
    assert result.members[0].oracle_csv_name == "OracleRequired.csv"
    assert result.members[0].skipped_rows == 3
    with zipfile.ZipFile(package) as archive:
        assert archive.namelist() == ["OracleRequired.csv"]
        rows = list(csv.reader(archive.read("OracleRequired.csv").decode().splitlines()))
        assert rows == [["1", "2", "END"]]
    assert audit.exists()
    assert "audit.json" not in inspect_fbdi_package(package)["members"]


def test_sample_package_requires_ready(tmp_path):
    catalog = _catalog(tmp_path / "blocked.json", status="BLOCKED")
    with pytest.raises(FbdiPackageError, match="blocked"):
        build_fbdi_sample_package(catalog, ["OracleRequired.csv"], tmp_path / "blocked.zip")


def test_sample_package_is_csv_only(tmp_path):
    catalog = _catalog(tmp_path / "ready.json")
    package = tmp_path / "sample.zip"
    result = build_fbdi_sample_package(catalog, ["OracleRequired.csv"], package)
    assert result.status == "READY_FOR_UPLOAD"
    assert inspect_fbdi_package(package)["members"] == ["OracleRequired.csv"]


def test_skip_cannot_remove_all_rows(tmp_path):
    catalog = _catalog(tmp_path / "process.json")
    source = tmp_path / "source.csv"
    source.write_text("one\ntwo\n", encoding="utf-8")
    with pytest.raises(FbdiPackageError, match="leaves no data rows"):
        build_fbdi_package_from_csvs(
            catalog,
            [FbdiCsvInput(str(source), target_csv_name="OracleRequired.csv", rows_to_skip=2)],
            tmp_path / "bad.zip",
        )

def test_validation_flag_defaults_to_n(tmp_path):
    catalog = _catalog(tmp_path / "process.json")
    source = tmp_path / "source.csv"
    source.write_text("1,2\n", encoding="utf-8")
    result = build_fbdi_package_from_csvs(
        catalog,
        [FbdiCsvInput(str(source), target_csv_name="OracleRequired.csv")],
        tmp_path / "default_validation.zip",
    )
    assert result.validation_flag == "N"
    assert result.validation_status == "NOT_REQUESTED"


def test_validation_flag_explicit_n_proceeds(tmp_path):
    catalog = _catalog(tmp_path / "process.json")
    result = build_fbdi_sample_package(
        catalog,
        ["OracleRequired.csv"],
        tmp_path / "validation_n.zip",
        validate_data="N",
    )
    assert result.validation_flag == "N"
    assert result.validation_status == "NOT_REQUESTED"


def test_validation_flag_y_is_reserved_and_fails_clearly(tmp_path):
    catalog = _catalog(tmp_path / "process.json")
    with pytest.raises(FbdiPackageError, match="reserved and not implemented"):
        build_fbdi_sample_package(
            catalog,
            ["OracleRequired.csv"],
            tmp_path / "validation_y.zip",
            validate_data="Y",
        )


def test_validation_flag_rejects_unknown_value(tmp_path):
    catalog = _catalog(tmp_path / "process.json")
    with pytest.raises(FbdiPackageError, match="must be 'Y' or 'N'"):
        build_fbdi_sample_package(
            catalog,
            ["OracleRequired.csv"],
            tmp_path / "validation_invalid.zip",
            validate_data="MAYBE",
        )


def test_ready_sample_uses_lineage_csv_positions(tmp_path):
    catalog_path = tmp_path / "journal_shape.json"
    physical_columns = [
        {"interface_column": "STATUS", "csv_position": 1, "csv_exported": True},
        {"interface_column": "ACTUAL_FLAG", "csv_position": 2, "csv_exported": True},
    ]
    physical_columns.extend(
        {"interface_column": f"SEGMENT{number}", "csv_position": number + 2, "csv_exported": True}
        for number in range(1, 31)
    )
    physical_columns.extend([
        {"interface_column": "ENTERED_DR", "csv_position": 33, "csv_exported": True},
        {"interface_column": "REFERENCE1", "csv_position": 34, "csv_exported": True},
    ])
    lineage = [
        {"physical_interface_column": "STATUS", "csv_position": 1, "projected_value": "NEW"},
        {"physical_interface_column": "ACTUAL_FLAG", "csv_position": 2, "projected_value": "A"},
        {"physical_interface_column": "SEGMENT1", "csv_position": 3, "projected_value": "01"},
        {"physical_interface_column": "SEGMENT5", "csv_position": 7, "projected_value": "000"},
        {"physical_interface_column": "ENTERED_DR", "csv_position": 33, "projected_value": "20065.38"},
        {"physical_interface_column": "REFERENCE1", "csv_position": 34, "projected_value": "Full Balance Type - EBS Ledger: Vision"},
    ]
    document = {
        "process": {"name": "Journal Shape", "release": "26C"},
        "files": [{
            "csv_file_name": "GlInterface.csv",
            "interface_table": "GL_INTERFACE",
            "columns": physical_columns,
            "sample_projection": {
                "status": "READY",
                "reasons": [],
                "rows": [{
                    "source_workbook_row": 7,
                    "values": ["NEW", "A", "01", "000", "20065.38", "Full Balance Type - EBS Ledger: Vision"] + [""] * 28,
                }],
                "row_audits": [{
                    "source_workbook_row": 7,
                    "populated_source_values": 6,
                    "projected_nonblank_values": 6,
                    "discarded_source_positions": [],
                    "collision_source_positions": [],
                    "value_preservation_percent": 100.0,
                    "lineage": lineage,
                }],
            },
        }],
    }
    catalog_path.write_text(json.dumps(document), encoding="utf-8")
    package_path = tmp_path / "journal.zip"
    build_fbdi_sample_package(catalog_path, ["GlInterface.csv"], package_path)
    with zipfile.ZipFile(package_path) as archive:
        rows = list(csv.reader(archive.read("GlInterface.csv").decode().splitlines()))
    row = rows[0]
    assert len(row) == 35
    assert row[0] == "NEW"
    assert row[1] == "A"
    assert row[2] == "01"
    assert row[6] == "000"
    assert row[7:32] == [""] * 25
    assert row[32] == "20065.38"
    assert row[33] == "Full Balance Type - EBS Ledger: Vision"
    assert row[34] == "END"


def test_ready_sample_without_lineage_is_blocked(tmp_path):
    catalog_path = _catalog(tmp_path / "no_lineage.json")
    document = json.loads(catalog_path.read_text(encoding="utf-8"))
    document["files"][0]["sample_projection"]["row_audits"] = []
    catalog_path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(FbdiPackageError, match="LINEAGE_ROW_COUNT_MISMATCH"):
        build_fbdi_sample_package(catalog_path, ["OracleRequired.csv"], tmp_path / "blocked.zip")


def test_duplicate_lineage_csv_position_is_blocked(tmp_path):
    catalog_path = _catalog(tmp_path / "collision.json")
    document = json.loads(catalog_path.read_text(encoding="utf-8"))
    document["files"][0]["sample_projection"]["row_audits"] = [{
        "source_workbook_row": 7,
        "populated_source_values": 2,
        "projected_nonblank_values": 2,
        "discarded_source_positions": [],
        "collision_source_positions": [],
        "value_preservation_percent": 100.0,
        "lineage": [
            {"physical_interface_column": "A", "csv_position": 1, "projected_value": "x"},
            {"physical_interface_column": "A", "csv_position": 1, "projected_value": "y"},
        ],
    }]
    document["files"][0]["sample_projection"]["rows"][0]["source_workbook_row"] = 7
    catalog_path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(FbdiPackageError, match="LINEAGE_POSITION_COLLISION"):
        build_fbdi_sample_package(catalog_path, ["OracleRequired.csv"], tmp_path / "blocked.zip")

def test_source_identity_overrides_shifted_lineage_position(tmp_path):
    path = tmp_path / "source_identity.json"
    columns = [
        {"interface_column": "SEGMENT6", "csv_position": 1, "csv_exported": True,
         "workbook_header": "Segment6", "source_workbook_position": 10},
        {"interface_column": "ENTERED_DR", "csv_position": 2, "csv_exported": True,
         "workbook_header": "Entered Debit", "source_workbook_position": 40},
        {"interface_column": "REFERENCE1", "csv_position": 3, "csv_exported": True,
         "workbook_header": "Reference 1", "source_workbook_position": 44},
    ]
    lineage = [
        {"physical_interface_column": "SEGMENT6", "csv_position": 1,
         "source_workbook_position": 40, "source_header": "Entered Debit",
         "projected_value": "20065.38"},
        {"physical_interface_column": "SEGMENT7", "csv_position": 2,
         "source_workbook_position": 44, "source_header": "Reference 1",
         "projected_value": "Long reference text"},
    ]
    doc = {"process": {"name": "Generic", "release": "26C"}, "files": [{
        "csv_file_name": "Generic.csv", "interface_table": "GENERIC_INT",
        "columns": columns,
        "sample_projection": {
            "status": "READY", "reasons": [],
            "rows": [{"source_workbook_row": 7, "values": ["20065.38", "Long reference text"]}],
            "row_audits": [{
                "source_workbook_row": 7, "populated_source_values": 2,
                "projected_nonblank_values": 2, "discarded_source_positions": [],
                "collision_source_positions": [], "value_preservation_percent": 100.0,
                "lineage": lineage,
            }],
        },
    }]}
    path.write_text(json.dumps(doc), encoding="utf-8")
    package = tmp_path / "generic.zip"
    build_fbdi_sample_package(path, ["Generic.csv"], package)
    with zipfile.ZipFile(package) as archive:
        row = next(csv.reader(archive.read("Generic.csv").decode().splitlines()))
    assert row == ["", "20065.38", "Long reference text", "END"]

def test_source_value_and_stale_destination_do_not_create_ambiguity(tmp_path):
    path = tmp_path / "identity_precedence.json"
    columns = [
        {"interface_column": "SEGMENT6", "csv_position": 1, "csv_exported": True,
         "source_header": "Segment 6"},
        {"interface_column": "ENTERED_DR", "csv_position": 2, "csv_exported": True,
         "source_header": "Entered DR"},
    ]
    lineage = [{
        "physical_interface_column": "SEGMENT6",
        "csv_position": 1,
        "source_header": "Entered DR",
        "source_value": "20065.38",
        "projected_value": "20065.38",
    }]
    doc = {"process": {"name": "Generic", "release": "26C"}, "files": [{
        "csv_file_name": "Generic.csv", "interface_table": "GENERIC_INT",
        "columns": columns,
        "sample_projection": {
            "status": "READY", "reasons": [],
            "rows": [{"source_workbook_row": 7, "values": ["20065.38"]}],
            "row_audits": [{
                "source_workbook_row": 7, "populated_source_values": 1,
                "projected_nonblank_values": 1, "discarded_source_positions": [],
                "collision_source_positions": [], "value_preservation_percent": 100.0,
                "lineage": lineage,
            }],
        },
    }]}
    path.write_text(json.dumps(doc), encoding="utf-8")
    package = tmp_path / "generic.zip"
    build_fbdi_sample_package(path, ["Generic.csv"], package)
    with zipfile.ZipFile(package) as archive:
        row = next(csv.reader(archive.read("Generic.csv").decode().splitlines()))
    assert row == ["", "20065.38", "END"]