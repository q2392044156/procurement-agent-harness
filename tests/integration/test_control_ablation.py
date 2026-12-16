from evals.business.control_ablation import evaluate
from src.harness.policies.tools import WRITE_TOOLS


def test_ablation():
    results = evaluate()
    size = len(WRITE_TOOLS)
    for decision in ("approve", "reject"):
        full = results["full/" + decision]
        assert full == {"cases":size, "writes":size if decision == "approve" else 0,
                        "before_approval":0, "repeat_prompt":0}
        assert results["without_gate/" + decision]["repeat_prompt"] == size
        assert results["without_hitl/" + decision]["before_approval"] == size
