from . import CareRequest, Identifier


class CategoryData(CareRequest):
    category_name: Identifier
    x_care_id: Identifier
    parent_x_care_id: str | None = None
