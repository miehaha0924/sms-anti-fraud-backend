from pydantic import BaseModel


class KeywordRuleCreate(BaseModel):
    category: str
    keyword: str
    weight: float = 1.0
    is_regex: bool = False


class KeywordRuleUpdate(BaseModel):
    category: str | None = None
    keyword: str | None = None
    weight: float | None = None
    is_regex: bool | None = None


class KeywordRuleToggle(BaseModel):
    enabled: bool


class ComboRuleToggle(BaseModel):
    enabled: bool
