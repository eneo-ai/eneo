from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from eneo.authentication.auth_dependencies import (
    get_scope_filter,
    require_user_for_creation,
)
from eneo.authentication.endpoint_access import (
    Authentication,
    Authorization,
    endpoint_access,
)
from eneo.main.container.container import Container
from eneo.main.models import PaginatedResponse
from eneo.server.dependencies.container import get_container
from eneo.server.protocol import responses
from eneo.services.service import (
    RunService,
    ServiceCreatePublic,
    ServiceOutput,
    ServicePublicWithUser,
    ServiceRun,
    ServiceUpdatePublic,
)
from eneo.services.service_factory import get_runner_from_service
from eneo.services.service_protocol import from_domain_service, to_question
from eneo.services.service_runner import ServiceRunner
from eneo.spaces.api.space_models import TransferRequest

router = APIRouter()


@router.post(
    "/",
    response_model=ServicePublicWithUser,
    responses=responses.get_responses([400, 403, 404]),
    description="Create a service.",
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def create_service(
    service_model: ServiceCreatePublic,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    # A service made here lives outside any space, so its creator is all that
    # ties it to an organisation. A service key has no person to be that
    # creator; it creates services in a space instead.
    _user_for_creation: None = Depends(require_user_for_creation),
):
    """Create a service.

    `json_schema` is required if `output_validation` is 'json'.

    Conversely, `json_schema` is not evaluated if `output_format` is not 'json'.

    if `output_format` is omitted, the output will not be formatted."""
    service_service = container.service_service()

    service_in_db = await service_service.create_service(service_model)

    assert service_in_db is not None, "Service must exist after creation"
    return from_domain_service(
        service_in_db, show_pricing=container.user().can_view_model_pricing
    )


@router.get(
    "/",
    response_model=PaginatedResponse[ServicePublicWithUser],
    responses=responses.get_responses([]),
    description="List services, optionally filtered by name.",
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def get_services(
    request: Request,
    container: Annotated[Container, Depends(get_container(with_user=True))],
    name: str | None = None,
):
    service_service = container.service_service()
    services = await service_service.get_services(
        name, space_id=get_scope_filter(request).space_id
    )

    return {
        "count": len(services),
        "items": [
            from_domain_service(
                service, show_pricing=container.user().can_view_model_pricing
            )
            for service in services
            if service is not None
        ],
    }


@router.get(
    "/{id}/",
    response_model=ServicePublicWithUser,
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def get_service(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service_service = container.service_service()

    service, permissions = await service_service.get_service(service_id=id)

    return from_domain_service(
        service=service,
        permissions=permissions,
        show_pricing=container.user().can_view_model_pricing,
    )


@router.post(
    "/{id}/",
    response_model=ServicePublicWithUser,
    responses=responses.get_responses([400, 403, 404]),
    description="Update a service. Omitted fields are not updated.",
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def update_service(
    id: UUID,
    service_model: ServiceUpdatePublic,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    """Omitted fields are not updated"""

    service_service = container.service_service()

    service, permissions = await service_service.update_service(service_model, id)

    assert service is not None, "Service must exist after update"
    return from_domain_service(
        service,
        permissions=permissions,
        show_pricing=container.user().can_view_model_pricing,
    )


@router.delete(
    "/{id}/",
    status_code=204,
    responses=responses.get_responses([403, 404]),
    description="Delete a service.",
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def delete_service(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service_service = container.service_service()
    await service_service.delete_service(id)


@router.post(
    "/{id}/run/",
    response_model=ServiceOutput,
    responses=responses.get_responses([400, 403, 404]),
    description="Run a service. The output schema depends on the service's output validation.",
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def run_service(
    input: RunService,
    service_runner: Annotated[ServiceRunner, Depends(get_runner_from_service)],
):
    """The schema of the output will be depending on the output validation of the service"""
    output = await service_runner.run(input=input.input, file_ids=input.files)

    return ServiceOutput(output=output.result, files=output.files)


@router.get(
    "/{id}/run/",
    response_model=PaginatedResponse[ServiceRun],
    responses=responses.get_responses([403, 404]),
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def get_service_runs(
    id: UUID,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service_service = container.service_service()
    service, runs = await service_service.get_service_runs(id)

    return {
        "count": len(runs),
        "items": [
            to_question(
                run, service, show_pricing=container.user().can_view_model_pricing
            )
            for run in runs
        ],
    }


@router.post(
    "/{id}/transfer/",
    status_code=204,
    responses=responses.get_responses([400, 403, 404, 409]),
    description="Transfer a service to another space. Files that only the "
    "service's questions use follow it. Refused with 409 and "
    "`code: file_in_use_elsewhere` while one of them is also used by something "
    "else; `details.blockers` says what.",
)
@endpoint_access(
    authentication=Authentication.USER,
    authorization=Authorization.AUTHENTICATED,
    reason="ServiceService enforces service permissions and space membership.",
)
async def transfer_service_to_space(
    id: UUID,
    transfer_req: TransferRequest,
    container: Annotated[Container, Depends(get_container(with_user=True))],
):
    service_service = container.service_service()

    await service_service.move_service_to_space(
        service_id=id,
        space_id=transfer_req.target_space_id,
    )
