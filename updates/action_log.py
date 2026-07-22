from __future__ import annotations

from .models import ClientDistribution, UserActionLog


def log_user_action(
    *,
    actor=None,
    action_type: str,
    title: str,
    distribution: ClientDistribution | None = None,
    description: str = "",
    metadata: dict | None = None,
) -> UserActionLog:
    user = actor if getattr(actor, "is_authenticated", False) else None
    return UserActionLog.objects.create(
        actor=user,
        distribution=distribution,
        action_type=action_type,
        title=title,
        description=description,
        distribution_distr_no=distribution.distr_no if distribution else "",
        distribution_title=distribution.client_title if distribution else "",
        metadata=metadata or {},
    )
