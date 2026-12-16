"""Single composition point for execution policy. No agent or transport imports."""
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware, ModelCallLimitMiddleware, ToolCallLimitMiddleware,
)

from src.core.settings import MAX_MODEL_CALLS, MAX_TOOL_CALLS
from src.harness.policies.tools import INTERRUPT_ON_TOOLS
from src.harness.review.phase import HarnessPhaseMiddleware, load_harness_config
from src.harness.review.gate import SafeRubricMiddleware, ReviewExecutionGate
from src.harness.review import router


def build_controls(health, capabilities, grader):
    config = load_harness_config()
    review = config.get("review", {})
    # after_agent runs in reverse order: gate -> grader -> phase.
    return [
        health,
        HarnessPhaseMiddleware(router_model=router.build_review_router(review)),
        *capabilities,
        SafeRubricMiddleware(model=grader, max_iterations=review.get("max_iterations", 3)),
        ReviewExecutionGate(config),
        HumanInTheLoopMiddleware(interrupt_on=dict(INTERRUPT_ON_TOOLS)),
        *call_limits(),
    ]


def call_limits():
    """Separate counters per graph run, including delegated runs."""
    return [ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS),
            ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS)]
