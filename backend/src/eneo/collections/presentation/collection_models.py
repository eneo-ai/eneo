from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel

from eneo.embedding_models.presentation.embedding_model_models import (
    EmbeddingModelPublic,
)
from eneo.main.models import BaseResponse, ResourcePermissionsMixin
from eneo.widgets.domain.widget_repo import WidgetExposureAssessment
from eneo.widgets.presentation.widget_models import WidgetExposureStatus

if TYPE_CHECKING:
    from eneo.collections.domain.collection import Collection


class CollectionMetadata(BaseModel):
    num_info_blobs: int
    size: int


class CollectionPublic(ResourcePermissionsMixin, BaseResponse):
    name: str
    embedding_model: EmbeddingModelPublic
    metadata: CollectionMetadata
    space_id: UUID

    @classmethod
    def from_domain(cls, collection: "Collection"):
        return cls(
            id=collection.id,
            created_at=collection.created_at,
            updated_at=collection.updated_at,
            name=collection.name,
            embedding_model=EmbeddingModelPublic.from_domain(
                collection.embedding_model
            ),
            metadata=CollectionMetadata(
                num_info_blobs=collection.num_info_blobs,
                size=collection.size,
            ),
            permissions=collection.permissions,
            space_id=collection.space_id,
        )


class CollectionDetailsPublic(CollectionPublic, WidgetExposureStatus):
    @classmethod
    def from_domain(
        cls,
        collection: "Collection",
        *,
        exposure: WidgetExposureAssessment = WidgetExposureAssessment(),
    ):
        return cls(
            **CollectionPublic.from_domain(collection).model_dump(),
            widget_exposure=exposure.current,
            exposed_on_publication=exposure.exposed_on_publication,
        )


class CollectionUpdate(BaseModel):
    name: str
