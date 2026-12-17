from __future__ import annotations

from conftest import SAMPLE, upload
from pptx import Presentation
from pptx.util import Inches


def test_document_quality_report(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)

    documents = client.get(f"/v1/knowledge-bases/{kb['id']}/documents").json()
    quality = documents[0]["quality"]

    assert quality["engine"] == "text"
    assert quality["chunks"] == documents[0]["chunk_count"]
    assert quality["tables"] == 0
    assert quality["empty_pages"] == 0
    assert quality["boilerplate_lines"] == 0
    assert quality["blocks"] > 0
    assert quality["warnings"] == []
    assert quality["tokens"] > 0


def test_pptx_upload_end_to_end(client, kb, tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "巡检规范"
    slide.placeholders[1].text_frame.text = "每日巡检一次"

    table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
    table.cell(0, 0).text = "型号"
    table.cell(0, 1).text = "上限"
    table.cell(1, 0).text = "E-201"
    table.cell(1, 1).text = "75℃"

    path = tmp_path / "deck.pptx"
    presentation.save(path)

    response = client.post(
        f"/v1/knowledge-bases/{kb['id']}/documents",
        files=[
            (
                "files",
                (
                    "deck.pptx",
                    path.read_bytes(),
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ),
            )
        ],
    )
    assert response.status_code == 202, response.text

    document = client.get(f"/v1/documents/{response.json()['accepted'][0]['id']}").json()
    assert document["status"] == "ready"
    assert document["chunk_count"] > 0
    assert document["quality"]["engine"] == "pptx"
    assert document["quality"]["pages"] == 1

    chunks = client.get(f"/v1/documents/{document['id']}/chunks").json()["items"]
    text = "\n".join(item["text"] for item in chunks)
    assert "型号: E-201；上限: 75℃" in text
