"""Managed workspace and lifecycle middleware share the same stable proxy."""
from dataclasses import dataclass

from deepagents.backends import StateBackend
from src.agent.bootstrap import bootstrap_sandbox
from src.agent.skills.restore import UserSkillsRestoreMiddleware
from src.agent.skills.sync import SkillsSyncMiddleware
from src.core.logging import agent_logger
from src.core.paths import SKILLS_DIR
from src.core.settings import SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS
from src.sandbox.health_middleware import SandboxHealthMiddleware
from src.sandbox.holder import set_sandbox
from src.sandbox.proxy import SandboxBackendProxy


@dataclass
class Workspace:
    backend: object
    manager: object = None

    @property
    def managed(self):
        return self.manager is not None

    def lifecycle(self, user_id, store):
        proxy = self.backend if self.managed else None
        sync = SkillsSyncMiddleware(skills_dir=SKILLS_DIR, sandbox_backend=proxy)
        restore = UserSkillsRestoreMiddleware(store=store, user_id=user_id, sandbox_backend=proxy)

        def rebuild(_replacement):
            bootstrap_sandbox(proxy)
            sync.invalidate()
            restore.invalidate()
            sync.sync_now()
            restore.restore_now()

        health = SandboxHealthMiddleware(
            sandbox_manager=self.manager, user_id=user_id, sandbox_backend=proxy,
            on_rebuild=rebuild if proxy else None, check_interval=SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS)
        return health, sync, restore


def build_workspace(user_id):
    from src.sandbox.manager import sandbox_manager
    try:
        proxy = SandboxBackendProxy(sandbox_manager.get_sandbox(user_id))
        bootstrap_sandbox(proxy)
        set_sandbox(proxy, user_id)
        return Workspace(proxy, sandbox_manager)
    except Exception as exc:
        agent_logger.warning(f"Sandbox unavailable, disabling execution: {exc}")
        set_sandbox(None, user_id)
        return Workspace(StateBackend())
