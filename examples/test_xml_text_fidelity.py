"""Regression tests: query results must keep text exactly as Fusion sent it when all_varchar=True (added 2026-12-24).

pd.read_xml used to guess every column's type, so a text value such as 007 or 0100 became the number 7 or 100 BEFORE the
all_varchar conversion ran, and an amount such as 12.50 became 12.5. These tests protect the fix (dtype=str when all_varchar is True)
and the behaviour that must not change (all_varchar=False still returns real numbers). No test contacts Fusion.
"""
import base64

import pandas as pd
import pytest

from querysaas.oracle_fusion import FusionConnection

convert = FusionConnection._xml_to_dataframe


def _xml(rows, columns):
    def cell(name, value):
        return "<%s/>" % name if value is None else "<%s>%s</%s>" % (name, value, name)
    body = "".join("<G_1>" + "".join(cell(c, v) for c, v in zip(columns, row)) + "</G_1>" for row in rows)
    return base64.b64encode(('<?xml version="1.0" encoding="UTF-8"?><DATA_DS>%s</DATA_DS>' % body).encode("utf-8")).decode("ascii")


COLUMNS = ["CODE", "SEGMENT", "NAME", "AMOUNT", "THE_DATE", "PADDED", "EMPTY"]
ROWS = [["007", "0100", "caf\u00e9", "12.50", "2026-12-01", "  pad  ", None], ["8", "0200", "plain", "3", "2026-12-02", "y", ""]]


def test_leading_zeros_survive_when_all_varchar_is_true():
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    assert frame["CODE"].tolist() == ["007", "8"]
    assert frame["SEGMENT"].tolist() == ["0100", "0200"]


def test_trailing_zeros_of_an_amount_survive():
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    assert frame["AMOUNT"].tolist() == ["12.50", "3"]


def test_every_other_text_value_is_unchanged():
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    assert frame["NAME"][0] == "caf\u00e9"
    assert frame["THE_DATE"].tolist() == ["2026-12-01", "2026-12-02"]
    assert frame["PADDED"][0] == "  pad  "


def test_every_column_is_pandas_string_dtype():
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    assert all(str(dtype) == "string" for dtype in frame.dtypes)


def test_missing_values_are_still_missing_not_the_text_none_or_nan():
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    assert pd.isna(frame["EMPTY"][0])
    assert frame["EMPTY"].astype("object").tolist()[0] is not None or pd.isna(frame["EMPTY"][0])
    assert "None" not in frame["EMPTY"].dropna().tolist() and "nan" not in frame["EMPTY"].dropna().tolist()


def test_all_varchar_false_still_returns_real_numbers():
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=False)
    assert frame["CODE"].tolist() == [7, 8]
    assert str(frame["CODE"].dtype) == "int64"
    assert frame["AMOUNT"].tolist() == [12.5, 3.0]
    assert str(frame["AMOUNT"].dtype) == "float64"


def test_the_default_is_still_all_varchar_false():
    frame = convert(_xml(ROWS, COLUMNS))
    assert str(frame["CODE"].dtype) == "int64"


def test_empty_results_are_unchanged():
    assert convert(None, all_varchar=True).empty
    assert convert("", all_varchar=True).empty
    assert convert(base64.b64encode(b"<DATA_DS/>").decode(), all_varchar=True).empty


def test_a_single_row_and_a_single_column_work():
    frame = convert(_xml([["0042"]], ["CODE"]), all_varchar=True)
    assert frame["CODE"].tolist() == ["0042"]


def test_the_csv_written_from_the_frame_keeps_the_zeros(tmp_path):
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    target = tmp_path / "out.csv"
    frame.to_csv(target, index=False, lineterminator="\n")
    lines = target.read_text(encoding="utf-8").splitlines()
    assert lines[1].startswith("007,0100,caf\u00e9,12.50,")


def test_duckdb_receives_the_text_unchanged():
    duckdb = pytest.importorskip("duckdb")
    frame = convert(_xml(ROWS, COLUMNS), all_varchar=True)
    connection = duckdb.connect(":memory:")
    connection.register("t", frame)
    rows = connection.execute("SELECT CODE, SEGMENT, AMOUNT, typeof(CODE) FROM t ORDER BY CODE").fetchall()
    assert rows[0] == ("007", "0100", "12.50", "VARCHAR")


def test_a_whole_column_of_numbers_with_a_missing_value_keeps_every_digit():
    frame = convert(_xml([["000123"], [None], ["004560"]], ["ID"]), all_varchar=True)
    assert frame["ID"].dropna().tolist() == ["000123", "004560"]
    assert pd.isna(frame["ID"][1])


def test_a_long_digit_string_is_not_rounded():
    frame = convert(_xml([["12345678901234567890"]], ["ID"]), all_varchar=True)
    assert frame["ID"].tolist() == ["12345678901234567890"]
