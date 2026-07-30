from pydantic import BaseModel


class PhoneMaskRuleCreate(BaseModel):
    name: str
    mask_type: str = "middle"
    reveal_prefix: int = 3
    mask_length: int = 4
    reveal_suffix: int = 4


class PhoneMaskRuleUpdate(BaseModel):
    name: str | None = None
    mask_type: str | None = None
    reveal_prefix: int | None = None
    mask_length: int | None = None
    reveal_suffix: int | None = None
    enabled: bool | None = None


class PhoneMaskRuleResponse(BaseModel):
    id: int
    name: str
    mask_type: str
    reveal_prefix: int
    mask_length: int
    reveal_suffix: int
    enabled: bool


class MaskPreviewResponse(BaseModel):
    original: str
    masked: str
    rule_id: int | None
    rule_name: str | None
