"""Validate bindings and initialize metadata preview before the shared OTel extension.

Bindings are checked against the database at startup, before any event can be
observed. Invalid configuration disables preview without disrupting Dify startup.
Global provider setup belongs to ext_otel; no business credentials are changed.
"""

import atexit
import logging
import os
from typing import TYPE_CHECKING

from configs import dify_config

if TYPE_CHECKING:
    from dify_app import DifyApp

logger = logging.getLogger(__name__)
_lifecycle_registered = False


def init_app(app: "DifyApp") -> None:
    global _lifecycle_registered
    if not dify_config.AGENT365_ENABLED:
        return

    from integrations.agent365 import hooks
    from integrations.agent365.observation import install

    hooks.set_observer(None)
    install(None)
    try:
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        from extensions.ext_database import db
        from integrations.agent365.identity import IdentityRegistry, parse_bindings
        from integrations.agent365.runtime import PreviewObserver
        from models.model import App

        bindings = parse_bindings(dify_config.AGENT365_BINDINGS_JSON)
        with app.app_context(), Session(db.engine) as session:
            for binding in bindings:
                if not binding.enabled:
                    continue
                found = session.scalar(
                    select(App.id).where(
                        App.id == str(binding.dify_app_id), App.tenant_id == str(binding.dify_tenant_id)
                    )
                )
                if found is None:
                    raise ValueError("Configured application does not belong to the configured workspace")
        registry = IdentityRegistry(bindings)
        app.extensions["agent365_bindings"] = (registry, bindings)
        observer = PreviewObserver(
            registry,
            capacity=dify_config.AGENT365_QUEUE_SIZE,
            max_bytes=dify_config.AGENT365_MAX_EVENT_BYTES,
            max_age=dify_config.AGENT365_MAX_EVENT_AGE_SECONDS,
        )
        if not _lifecycle_registered:
            if hasattr(os, "register_at_fork"):
                os.register_at_fork(after_in_child=hooks.after_fork)
            atexit.register(hooks.shutdown)
            _lifecycle_registered = True
        hooks.set_observer(observer)
        app.extensions["agent365_preview"] = observer
        logger.info("Agent365 metadata preview initialized; span/export setup belongs to ext_otel")
    except Exception as exc:
        # Validation errors can contain original input; log only the exception class.
        logger.exception(
            "Agent365 preview disabled after initialization failure (%s)", type(exc).__name__, exc_info=False
        )
