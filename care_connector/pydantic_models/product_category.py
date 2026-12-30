from uuid import UUID

from pydantic import Field, model_validator

from . import CareRequest, Identifier


class CatalogData(CareRequest):
    facility_external_id: UUID | None = None
    slug: str | None = Field(default=None, max_length=255, pattern=r"^[a-zA-Z0-9_-]+$")
    source_revision: int | None = Field(default=None, strict=True, gt=0, le=2147483647)

    @model_validator(mode="after")
    def check_facility_slug(self):
        if self.slug and (
            not self.facility_external_id or not self.slug.startswith(f"f-{self.facility_external_id}-")
        ):
            raise ValueError("A service catalog slug must belong to the indicated CARE facility")
        return self


class CategoryData(CatalogData):
    category_name: Identifier
    x_care_id: Identifier
    parent_x_care_id: str | None = None
    retired: bool | None = None
