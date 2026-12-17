from __future__ import annotations

from conftest import SAMPLE, upload

from lamplume.services.answer_eval import evaluate_dataset, parse_judgement


class FakeJudge:
    model = "fake-judge"

    def __init__(self) -> None:
        self.judge_calls = 0

    def chat(self, messages, **kwargs) -> str:
        system = messages[0]["content"]
        if system.startswith("你是严格的"):
            self.judge_calls += 1
            return '{"correct":1,"faithful":1,"cited":1,"reason":"数值一致"}'
        question = messages[-1]["content"]
        if "CEO" in question:
            return "根据现有资料无法回答。"
        return "E-201 的最大工作压力为 0.8MPa [1]。"


def test_parse_judgement_handles_noise():
    assert parse_judgement('ok {"correct":1,"faithful":0,"cited":1}')["faithful"] == 0
    assert parse_judgement("```json\n{\"correct\":0}\n```")["correct"] == 0
    fallback = parse_judgement("无法解析")
    assert fallback["correct"] == 0
    assert "无法解析" in fallback["reason"]


def test_answer_eval_scores_correctness_and_refusal(client, kb):
    upload(client, kb["id"], "E-201.md", SAMPLE)
    dataset = client.post(
        "/v1/eval/datasets", json={"kb_id": kb["id"], "name": "答案评测"}
    ).json()

    client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={
            "question": "E-201 最大工作压力是多少？",
            "expected_answer": "0.8MPa",
            "keywords": ["0.8MPa"],
        },
    )
    client.post(
        f"/v1/eval/datasets/{dataset['id']}/cases",
        json={"question": "公司 CEO 是谁？", "expect_no_answer": True},
    )

    fake = FakeJudge()
    report = evaluate_dataset(dataset["id"], llm=fake)

    assert report["cases"] == 2
    assert report["answerable_cases"] == 1
    assert report["no_answer_cases"] == 1
    assert report["answer_correctness"] == 1.0
    assert report["faithfulness"] == 1.0
    assert report["citation_rate"] == 1.0
    assert report["refusal_accuracy"] == 1.0
    assert fake.judge_calls == 1  # only the answerable case is judged
