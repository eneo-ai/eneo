# Copyright (c) 2026 Sundsvalls Kommun
#
# Licensed under the MIT License.


from uuid import UUID

from eneo.roles.role import RoleInDB
from eneo.tenants.tenant import TenantInDB
from eneo.users.user import UserInDB, UserState
from eneo.widgets.domain.visitor import WidgetVisitorContext
from eneo.widgets.domain.widget import Widget
from eneo.widgets.domain.widget_policy import WidgetPolicy


def build_visitor_user(
    widget: Widget, visitor_id: UUID, tenant: TenantInDB, *, preview: bool = False
) -> UserInDB:
    """Synthetic ``UserInDB`` for an anonymous widget visitor.

    Same pattern as service keys: no ``users`` row, no tenant permissions,
    and ``active_widget`` is the only thing the space actor and the session
    service key on. The id is the visitor id so logs correlate with the
    session's ``visitor_id`` without ever being persisted as ``user_id``.

    The organisation's widget policy also applies to previews.
    """
    assert widget.id is not None
    policy = WidgetPolicy.from_tenant(tenant.widget_policy)
    role = RoleInDB(
        id=widget.id,
        tenant_id=widget.tenant_id,
        name=f"Widget Visitor Role ({widget.name})",
        permissions=[],
    )
    return UserInDB(
        id=visitor_id,
        email=f"visitor-{visitor_id.hex[:12]}@widget-visitor.eneo",
        username=f"Widget visitor ({widget.public_id})",
        state=UserState.ACTIVE,
        tenant_id=widget.tenant_id,
        tenant=tenant,
        active_widget=WidgetVisitorContext(
            widget_id=widget.id,
            visitor_id=visitor_id,
            tenant_id=widget.tenant_id,
            space_id=widget.space_id,
            target_id=widget.target_id,
            token_generation=widget.token_generation,
            preview=preview,
            never_persist=widget.privacy.never_persists,
            retention_days=policy.conversation_retention_days(widget),
            allow_external_tools=policy.allow_external_tools,
            allow_web_search=policy.allow_web_search,
            access=policy.access_scope(widget.approved_access),
            allow_specialists=widget.can_consult_specialists(preview=preview),
        ),
        roles=[role],
        used_tokens=0,
        email_verified=True,
        is_active=True,
    )
