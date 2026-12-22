from __future__ import annotations

from pathlib import Path

from docx import Document

from docclean.analysis.sourcecheck import check_source


def _make_docx(path: Path, *, drop_44_4_sentence: bool = False,
               skip_44_4: bool = False,
               change_number: bool = False, table_value: str = "12.5",
               include_note: bool = True) -> Path:
    doc = Document()
    doc.add_paragraph("4.4.3 调查范围应包括库区消落带全部桑树种植区域，并按高程带分层记录。")
    if not skip_44_4:
        doc.add_paragraph("4.4.4 样地设置应覆盖不同淹水时长，每个高程带不少于三个固定样地。")
    if not drop_44_4_sentence and not skip_44_4:
        doc.add_paragraph("样地内应记录桑树存活率、地径和株高，并拍摄固定角度照片。")
    doc.add_paragraph("4.4.5 监测频次为每年两次，分别安排在汛前和汛后完成野外调查。")
    doc.add_paragraph("调查面积不少于 15.5 hm2" if change_number else "调查面积不少于 12.5 hm2")
    doc.add_paragraph("表1 测试表")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "指标"
    table.cell(0, 1).text = "数值"
    table.cell(1, 0).text = "保存率"
    table.cell(1, 1).text = f"{table_value}%"
    if include_note:
        doc.add_paragraph("注：保存率为三次调查的平均值。")
    doc.save(str(path))
    return path


def _cleaned(*, drop_44_4_sentence: bool = False, skip_44_4: bool = False,
             change_number: bool = False,
             table_value: str = "12.5", include_note: bool = True) -> str:
    lines = [
        "## 4.4.3 调查范围",
        "调查范围应包括库区消落带全部桑树种植区域，并按高程带分层记录。",
        "",
    ]
    if not skip_44_4:
        lines += [
            "## 4.4.4 样地设置",
            "样地设置应覆盖不同淹水时长，每个高程带不少于三个固定样地。",
        ]
    if not drop_44_4_sentence and not skip_44_4:
        lines.append("样地内应记录桑树存活率、地径和株高，并拍摄固定角度照片。")
    lines += [
        "",
        "## 4.4.5 监测频次",
        "监测频次为每年两次，分别安排在汛前和汛后完成野外调查。",
        "",
        f"调查面积不少于 {'15.5' if change_number else '12.5'} hm2",
        "",
        "<table>",
        "<caption>表1 测试表</caption>",
        "<thead><tr><th>指标</th><th>数值</th></tr></thead>",
        "<tbody>",
        f"<tr><td>保存率</td><td>{table_value}%</td></tr>",
        "</tbody>",
        "</table>",
        "",
    ]
    if include_note:
        lines.append("注：保存率为三次调查的平均值。")
    return "\n".join(lines) + "\n"


def test_source_clause_reports_missing_paragraph_with_clause_and_line(tmp_path: Path):
    source = _make_docx(tmp_path / "规程.docx")
    result = check_source(source, _cleaned(drop_44_4_sentence=True), doc_name="规程")
    issues = [i for i in result.issues if i.check_id == "source-clause"]
    assert issues, [i.message for i in result.issues]
    issue = issues[0]
    assert issue.level == "fail"
    assert "4.4.4" in issue.message
    assert "Markdown 第" in issue.message
    assert issue.line and issue.line > 0


def test_number_change_is_review_not_silent_pass(tmp_path: Path):
    source = _make_docx(tmp_path / "规程.docx")
    result = check_source(source, _cleaned(change_number=True), doc_name="规程")
    issues = [i for i in result.issues if i.check_id == "source-number"]
    assert issues
    assert issues[0].level == "review"
    assert "12.5hm2" in issues[0].message.replace(" ", "")
    assert issues[0].line and issues[0].line > 0


def test_table_value_and_note_are_reported(tmp_path: Path):
    source = _make_docx(tmp_path / "规程.docx", table_value="12.5",
                        include_note=True)
    result = check_source(source, _cleaned(table_value="9.9", include_note=False),
                          doc_name="规程")
    ids = {i.check_id for i in result.issues}
    assert "source-table-value" in ids
    assert "source-table-note" in ids
    value_issue = next(i for i in result.issues if i.check_id == "source-table-value")
    assert value_issue.level == "fail"
    assert "第 1 个表格第 2 行第 2 列" in value_issue.message


def test_original_skipped_clause_is_not_filled(tmp_path: Path):
    # 原件本身就从 4.4.3 跳到 4.4.5；成果照录，不补 4.4.4、不改条号。
    source = _make_docx(tmp_path / "规程.docx", skip_44_4=True)
    cleaned = _cleaned(skip_44_4=True)
    result = check_source(source, cleaned, doc_name="规程")
    clause_issues = [i for i in result.issues if i.check_id == "source-clause"]
    assert not clause_issues
    assert "## 4.4.4" not in cleaned
    assert "## 4.4.6" not in cleaned
    assert "4.4.5" in cleaned


def test_pdf_without_text_layer_only_adds_review_note(tmp_path: Path):
    from pypdf import PdfWriter

    path = tmp_path / "扫描件.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with path.open("wb") as fh:
        writer.write(fh)
    result = check_source(path, "# 任意正文\n", doc_name="扫描件")
    assert not result.issues
    assert any("文本层" in note for note in result.notes)
