from __future__ import annotations

import json
from uuid import UUID

from eneo.flows.domain.flow import FlowPersistedJsonObject
from eneo.flows.flow_api_error_code import FlowApiErrorCode
from eneo.flows.flow_api_exceptions import FlowBadRequestException
from eneo.flows.flow_run_input_envelope import FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS
from eneo.main.config import get_settings


def reject_reserved_input_payload_keys(
    input_payload_json: FlowPersistedJsonObject | None,
) -> None:
    if input_payload_json is None:
        return
    reserved_keys = sorted(
        set(input_payload_json) & FLOW_RUN_RESERVED_INPUT_PAYLOAD_KEYS
    )
    if not reserved_keys:
        return
    raise FlowBadRequestException(
        "Flow run input_payload_json contains reserved orchestration keys.",
        code=FlowApiErrorCode.RUN_RESERVED_INPUT_PAYLOAD_KEY,
        context={"keys": reserved_keys},
    )


def inline_payload_size(
    payload: FlowPersistedJsonObject, *, allow_nan: bool = True
) -> int:
    return len(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=allow_nan,
        ).encode("utf-8")
    )


def ensure_inline_payload_size_allowed(
    *,
    flow_id: UUID,
    input_payload_json: FlowPersistedJsonObject | None,
    allow_nan: bool = True,
) -> None:
    """Refuse a payload over the inline limit, or one holding a lone surrogate:
    a JSON request can escape one, and it is a Python string that is not text,
    so it can be neither counted nor stored. The run's other encodings of the
    payload (its idempotency fingerprint) come after this check."""
    if input_payload_json is None:
        return
    try:
        payload_size = inline_payload_size(input_payload_json, allow_nan=allow_nan)
    except UnicodeEncodeError as exc:
        raise FlowBadRequestException(
            "Flow run input payload contains text that is not valid UTF-8.",
            code=FlowApiErrorCode.TYPED_IO_VALIDATION_FAILED,
            context={"flow_id": str(flow_id)},
        ) from exc
    except ValueError:
        raise FlowBadRequestException(
            "The JSON input must contain only finite numbers.",
            code=FlowApiErrorCode.TYPED_IO_VALIDATION_FAILED,
        ) from None
    max_inline_text_bytes = get_settings().flow_max_inline_text_bytes
    if payload_size <= max_inline_text_bytes:
        return
    raise FlowBadRequestException(
        "Flow run input payload exceeds allowed size limit.",
        code=FlowApiErrorCode.RUN_INPUT_PAYLOAD_TOO_LARGE,
        context={
            "flow_id": str(flow_id),
            "max_inline_text_bytes": max_inline_text_bytes,
        },
    )
