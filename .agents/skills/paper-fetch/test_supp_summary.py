"""Synthetic, offline summary tests. No original article, settings, or Office needed."""
import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import net
import supp_summary as summary


def workbook(rows, *, target="worksheets/sheet1.xml", extra="", second=False, prefix="", merges=()):
    """Small OOXML fixture, with both relative and package-absolute sheet targets."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    content = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as book:
        book.writestr("[Content_Types].xml",
                      '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                      f'<Override PartName="/xl/workbook.xml" ContentType="{content}.sheet.main+xml"/></Types>')
        book.writestr("_rels/.rels", f'<Relationships xmlns="{pkg}"><Relationship Id="id" '
                      f'Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        sheets = '<sheet name="PrivateSheet" r:id="s1" sheetId="1"/>'
        links = f'<Relationship Id="s1" Type="{rel}/worksheet" Target="{target}" {extra}/>'
        if second:
            sheets += '<sheet name="Other" r:id="s2" sheetId="2"/>'
            links += f'<Relationship Id="s2" Type="{rel}/worksheet" Target="/xl/worksheets/sheet2.xml"/>'
            book.writestr("xl/worksheets/sheet2.xml", f'<worksheet xmlns="{ns}"><sheetData>'
                          '<row><c><v>6789123</v></c></row></sheetData></worksheet>')
        book.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}" xmlns:r="{rel}">'
                      f'<sheets>{sheets}</sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{pkg}">{links}</Relationships>')
        book.writestr("xl/sharedStrings.xml", f'<sst xmlns="{ns}"><si><r><t>Com</t></r>'
                      '<r><t>pound</t></r></si><si><t>PrivateAnalyte</t></si></sst>')
        ranges = "".join(f'<mergeCell ref="{ref}"/>' for ref in merges)
        merge_xml = f"<mergeCells>{ranges}</mergeCells>" if merges else ""
        book.writestr("xl/worksheets/sheet1.xml", f'{prefix}<worksheet xmlns="{ns}">'
                      f'<dimension ref="A1"/><sheetData>{rows}</sheetData>{merge_xml}</worksheet>')
    return out.getvalue()


class TestSummary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("net.get", "socket.create_connection", "vault.user_dir", "subprocess.Popen"):
            guard = patch(name, side_effect=AssertionError("unexpected external operation"))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def read(self, data, ext="csv"):
        path = self.root / ("PrivateFilename." + ext)
        if isinstance(data, str):
            data = data.encode("utf-8")
        path.write_bytes(data)
        output = io.StringIO()
        try:
            with redirect_stderr(output), redirect_stdout(output):
                result = summary.summarize(path)
        finally:
            self.assertEqual(output.getvalue(), "")
            self.assertEqual(path.read_bytes(), data)
        # No dynamic keys or string values, even when the fixture contains private labels.
        self.assertEqual(set(result), {"tables"})
        for i, table in enumerate(result["tables"], 1):
            self.assertEqual(set(table), {"index", "rows", "columns", "header_rows", "empty", "numeric",
                                          "missing", "unparsed", "column_hints", "duplicate_header_hints",
                                          "replicate_hints", "numbered_group_hints"})
            self.assertEqual(set(table["column_hints"]), {"raw_measurement", "group_mean",
                                                          "compound_list", "identifier", "statistic",
                                                          "sample_measurement", "unknown"})
            all_columns = [col for cols in table["column_hints"].values() for col in cols]
            self.assertEqual(sorted(all_columns), list(range(1, table["columns"] + 1)))
            self.assertEqual(table["index"], i)
            self.assertEqual(sum(table[k] for k in ("numeric", "missing", "empty", "unparsed")),
                             (table["rows"] - table["header_rows"]) * table["columns"])
        self.assertNotRegex(json.dumps(result), r'Private|6789123|:\s*"|\["|[a-f0-9]{32}')
        return result["tables"]

    def test_csv_counts_roles_and_privacy(self):
        table, = self.read("\ufeffCompound,Private Rep1,Private rep2,Group mean,Tag, tag ,Raw value\r\n"
                           '"Private,Analyte",-1.8,+2e-3,0,,NA,6789123\r\n'
                           "PrivateOther,N.D.,.4,3.5 ± .4,  ,=Private()\r\n")
        self.assertEqual(table, {
            "index": 1, "rows": 3, "columns": 7, "header_rows": 1,
            "numeric": 5, "missing": 2, "empty": 3, "unparsed": 4,
            "column_hints": {"raw_measurement": [2, 3, 7], "group_mean": [4],
                             "compound_list": [1], "identifier": [], "statistic": [],
                             "sample_measurement": [], "unknown": [5, 6]},
            "numbered_group_hints": [],
            "duplicate_header_hints": [[5, 6]], "replicate_hints": [[2, 3]],
        })

    def test_tsv_nonfinite_censored_and_blank_rows(self):
        table, = self.read("化合物\t均值\t未知\n未检出\t1e900\t<0.2\n\n"
                           '"Private\nAnalyte"\t-6789123\tNaN\n', "tsv")
        self.assertEqual((table["rows"], table["numeric"], table["missing"],
                          table["empty"], table["unparsed"]), (4, 1, 2, 3, 3))
        self.assertEqual(table["column_hints"]["group_mean"], [2])

    def test_ambiguous_columns_are_not_evidence(self):
        table, = self.read("A1,A2,Rep 1,Rep 1,Mean Rep1,Mean Rep2,Raw,AVG\n1,2,3,4,5,6,NA,=Private()")
        self.assertEqual(table["column_hints"]["unknown"], list(range(1, 9)))
        self.assertEqual(table["duplicate_header_hints"], [[3, 4]])
        self.assertEqual(table["replicate_hints"], [])
        numeric, = self.read("1,2\n3,4\n")
        self.assertEqual((numeric["header_rows"], numeric["numeric"]), (0, 4))
        self.assertEqual(numeric["column_hints"]["unknown"], [1, 2])

    def test_replicate_groups_do_not_merge_methods_or_assume_numbered_samples(self):
        table, = self.read("A_rep1,A_rep2,B-rep-1,B-rep-2,Peak 1,Peak 2\n1,2,3,4,5,6")
        self.assertEqual(table["replicate_hints"], [[1, 2], [3, 4]])
        self.assertEqual(table["column_hints"]["unknown"], [5, 6])

    def test_xlsx_sparse_shared_inline_and_formula_without_office_packages(self):
        data = workbook('<row r="1"><c r="A1" t="s"><v>0</v></c>'
                        '<c r="C1" t="inlineStr"><is><t>Mean</t></is></c></row>'
                        '<row r="3"><c t="s"><v>1</v></c><c t="b"><v>1</v></c>'
                        '<c><f>WEBSERVICE("https://Private.invalid")</f><v>6789123</v></c></row>'
                        '<row r="4"><c t="e"><v>#N/A</v></c><c r="C4"><v>6789123</v></c></row>',
                        second=True)
        with patch.dict(sys.modules, {"openpyxl": None, "docx": None, "pandas": None}):
            first, second = self.read(data, "XLSX")
        self.assertEqual((first["rows"], first["columns"], first["numeric"], first["missing"],
                          first["empty"], first["unparsed"]), (4, 3, 1, 1, 4, 3))
        self.assertEqual(first["column_hints"]["compound_list"], [1])
        self.assertEqual(first["column_hints"]["group_mean"], [3])
        self.assertEqual(second["numeric"], 1)

    def test_leading_title_and_statistics_not_used_as_observations(self):
        table, = self.read("Private title,\nGene ID,log2(Fold Change)\nPrivate,1.3\nPrivate,ND")
        self.assertEqual((table["header_rows"], table["numeric"], table["missing"]), (2, 1, 1))
        self.assertEqual(table["column_hints"]["identifier"], [1])
        self.assertEqual(table["column_hints"]["statistic"], [2])
        self.assertEqual(table["column_hints"]["raw_measurement"], [])

    def test_mixed_case_multilingual_labels_and_formatted_means(self):
        table, = self.read("化合物名称,ＣＡＳ　Ｎｏ．,X mean ± SD,乙组平均值（mg/L）,SD,p-value,Raw measurement (ng/L)\n"
                           "Private,Private,3.4 ± .5,-6 +/- 1,0.5,1e-4,5")
        roles = table["column_hints"]
        self.assertEqual(roles["compound_list"], [1, 2])
        self.assertEqual(roles["group_mean"], [3, 4])
        self.assertEqual(roles["statistic"], [5, 6])
        self.assertEqual(roles["raw_measurement"], [7])
        self.assertEqual((table["numeric"], table["unparsed"]), (3, 4))

    def test_balanced_suffixes_are_not_explicit_replicates(self):
        table, = self.read("Compound name,X_1,X_2,Y-1,Y-2,Peak 1,Peak 2,Day 1,Day 2\n"
                           "Private,1,2,3,4,5,6,7,8")
        self.assertEqual(table["numbered_group_hints"], [[2, 3], [4, 5]])
        self.assertEqual(table["replicate_hints"], [])
        self.assertEqual(table["column_hints"]["unknown"], list(range(2, 10)))
        for labels in ("X1,X2,Y1,Y3", "X1,X2,X3,Y1", "X1,X2,Y1,Y1", "X1,Y1,X2,Y2"):
            table, = self.read("Compound," + labels + "\nPrivate,1,2,3,4")
            self.assertEqual(table["numbered_group_hints"], [])

    def test_sparse_titles_merges_and_numbered_measurements(self):
        rows = ('<row><c t="inlineStr"><is><t>Private mean title</t></is></c></row>'
                '<row><c t="s"><v>0</v></c><c t="inlineStr"><is><t>Relative abundance</t></is></c></row>'
                '<row>' + "".join(f'<c r="{c}3" t="inlineStr"><is><t>{v}</t></is></c>'
                                 for c, v in zip("BCDEFG", ("X1", "X2", "X3", "Y1", "Y2", "Y3"))) + "</row>"
                '<row><c t="s"><v>1</v></c>' + "<c><v>1</v></c>" * 6 + "</row>")
        table, = self.read(workbook(rows, merges=("A1:XFD1", "A2:A3", "B2:G2")), "xlsx")
        self.assertEqual((table["header_rows"], table["columns"], table["numeric"]), (3, 7, 6))
        self.assertEqual(table["column_hints"]["compound_list"], [1])
        self.assertEqual(table["column_hints"]["sample_measurement"], list(range(2, 8)))
        self.assertEqual(table["numbered_group_hints"], [[2, 3, 4], [5, 6, 7]])
        self.assertEqual(table["replicate_hints"], [])
        self.assertEqual(table["column_hints"]["raw_measurement"], [])

    def test_explicit_replicates_scoped_by_merged_headers(self):
        rows = ('<row><c t="s"><v>0</v></c><c t="inlineStr"><is><t>Private A</t></is></c>'
                '<c r="D1" t="inlineStr"><is><t>Private B</t></is></c></row>'
                '<row><c/><c t="inlineStr"><is><t>Rep1</t></is></c>'
                '<c t="inlineStr"><is><t>Rep2</t></is></c>'
                '<c t="inlineStr"><is><t>Rep1</t></is></c>'
                '<c t="inlineStr"><is><t>Rep2</t></is></c></row>'
                '<row><c t="s"><v>1</v></c>' + "<c><v>1</v></c>" * 4 + "</row>")
        spans = ("A1:A2", "B1:C1", "D1:E1")
        table, = self.read(workbook(rows, merges=spans), "xlsx")
        self.assertEqual(table["replicate_hints"], [[2, 3], [4, 5]])
        self.assertEqual(table["duplicate_header_hints"], [])
        table, = self.read(workbook(rows.replace("Private A", "Group means").replace("Private B", "SD"),
                                    merges=spans), "xlsx")
        self.assertEqual(table["replicate_hints"], [])
        self.assertEqual(table["column_hints"]["raw_measurement"], [])

    def test_full_height_merges_and_blank_rows(self):
        rows = ('<row><c t="inlineStr"><is><t>Private</t></is></c></row>'
                '<row><c t="s"><v>0</v></c><c t="inlineStr"><is><t>Mean</t></is></c></row>'
                '<row r="4"><c t="s"><v>1</v></c><c><v>5</v></c></row>')
        table, = self.read(workbook(rows, merges=("A1:B1", "A2:A3", "B2:B3")), "xlsx")
        self.assertEqual((table["header_rows"], table["empty"], table["numeric"]), (3, 0, 1))
        table, = self.read(workbook(rows, merges=("A1:B1",)), "xlsx")
        self.assertEqual((table["header_rows"], table["empty"]), (2, 2))

    def test_never_drop_first_numeric_missing_formula_or_formatted_result(self):
        for first in ("Private,1", "Private,ND", "Private,=Private()", "Private,5 ± 1", "Private,<0.2"):
            table, = self.read("Private title,\n" + first + "\nPrivate,2")
            self.assertEqual(table["header_rows"], 1)
        table, = self.read("Compound,,\nPrivate,Private,Private\nPrivate,1,2")
        self.assertEqual(table["header_rows"], 1)
        self.assertEqual(table["column_hints"]["compound_list"], [1])

    def test_derived_or_ambiguous_data_never_promoted_to_raw(self):
        table, = self.read("Normalized rep1,Normalized rep2,Mean Rep1,Mean Rep2,Raw materials,Raw,Unknown\n"
                           "1,2,3,4,5,6 ± 1,7 ± 1")
        self.assertEqual(table["replicate_hints"], [])
        self.assertEqual(table["column_hints"]["raw_measurement"], [])
        self.assertEqual(table["column_hints"]["group_mean"], [])

    def test_whole_group_consistency_and_unscoped_aggregates(self):
        for data in ("Group Mean,,\nCompound,Rep1,Rep2\nPrivate,1,2",
                     "Compound,Rep1,Rep2,Rep3\nPrivate,7,3 ± 2,1",
                     "Compound,Rep1,Rep2,Rep2\nPrivate,7,4,ND",
                     "Compound,Rep1 (ppm),Rep2 (ng/L)\nPrivate,5,6"):
            table, = self.read(data)
            self.assertEqual(table["replicate_hints"], [])
            self.assertEqual(table["column_hints"]["raw_measurement"], [])
        table, = self.read("Compound,Rep1 (ppm),Rep2 (ppm),Mean square error\nPrivate,1,2,0.2")
        self.assertEqual(table["replicate_hints"], [[2, 3]])
        self.assertEqual(table["column_hints"]["statistic"], [4])

    def test_equal_density_two_level_headers_and_vertical_mean(self):
        rows = ('<row><c t="inlineStr"><is><t>Mean</t></is></c>'
                '<c t="inlineStr"><is><t>Private</t></is></c></row>'
                '<row><c/><c t="inlineStr"><is><t>Rep1</t></is></c>'
                '<c t="inlineStr"><is><t>Rep2</t></is></c></row>'
                '<row>' + "<c><v>1</v></c>" * 3 + "</row>")
        merges = ("A1:A2", "B1:C1")
        table, = self.read(workbook(rows, merges=merges), "xlsx")
        self.assertEqual(table["header_rows"], 2)
        self.assertEqual(table["column_hints"]["group_mean"], [1])
        self.assertEqual(table["replicate_hints"], [[2, 3]])
        table, = self.read(workbook(rows.replace("Private", "均值"), merges=merges), "xlsx")
        self.assertEqual(table["column_hints"]["unknown"], [2, 3])
        self.assertEqual(table["replicate_hints"], [])

    def test_merge_errors_fail_without_content(self):
        for bad in (("B2:A1",), ("A1:B2", "B1:C2"), ("A1:XFE1",), ("Private:ABC",)):
            with self.assertRaises(net.Failure) as caught:
                self.read(workbook("<row/>", merges=bad), "xlsx")
            self.assertEqual(caught.exception.code, "summary_invalid")

    def test_unsafe_or_malformed_input_fails_privately(self):
        for data, ext in (
            (b"Private,\xff", "csv"), ('"Private', "csv"), ("<html>Private</html>", "tsv"),
            (b"Private", "xlsx"), (workbook("", target="https://Private.invalid/"), "xlsx"),
            (workbook("", extra='TargetMode="External"'), "xlsx"),
            (workbook("", prefix='<!DOCTYPE worksheet [<!ENTITY x SYSTEM "file:///Private">]>'), "xlsx"),
            (workbook('<row><c t="s"><v>-1</v></c></row>'), "xlsx"),
            (workbook('<row r="1_0"/>'), "xlsx"),
            (workbook('</sheetData><sheetData>'), "xlsx"),
        ):
            with self.assertRaises(net.Failure) as caught:
                self.read(data, ext)
            self.assertEqual(caught.exception.code, "summary_invalid")
            self.assertNotIn("Private", str(caught.exception))
        with self.assertRaises(net.Failure) as caught:
            self.read("Private", "xlsm")
        self.assertEqual(caught.exception.code, "summary_unsupported")

    def test_limits_fail_without_partial_result(self):
        for data, ext in (("," * summary.MAX_COLUMNS, "csv"), ("z" * (summary.MAX_CHARS + 1), "csv"),
                          (workbook('<row r="1048576"/>'), "xlsx"),
                          (workbook('<row><c r="XFD1"/></row>'), "xlsx")):
            with self.assertRaises(net.Failure) as caught:
                self.read(data, ext)
            self.assertEqual(caught.exception.code, "summary_limit")
        for key, maximum in (("MAX_TABLES", 1), ("MAX_CELLS", 1), ("MAX_BYTES", 16), ("MAX_EXPANDED", 16)):
            with patch.object(summary, key, maximum), self.assertRaises(net.Failure) as caught:
                self.read(workbook('<row><c><v>1</v></c></row>', second=True), "xlsx")
            self.assertEqual(caught.exception.code, "summary_limit")


if __name__ == "__main__":
    unittest.main()
