from pydantic import BaseModel, StrictBool


class CreateKeyRequest(BaseModel):
    name: str = ""
    own_model_only: bool = False


class ChangeKeyRequest(BaseModel):
    # Strict: "no" must not be read as a yes, nor anything unclear as a no.
    own_model_only: StrictBool


class CreateKeyResponse(BaseModel):
    id: str
    key: str
    key_prefix: str
    name: str
    created_at: str
    own_model_only: bool = False
    warning: str = "Save this key now. It cannot be shown again."


class KeyInfo(BaseModel):
    id: str
    key_prefix: str
    name: str
    created_at: str
    last_used_at: str | None
    revoked: bool
    own_model_only: bool = False


class UsageStats(BaseModel):
    current_month: dict
    api_keys: list[dict]


class RateLimitError(BaseModel):
    error: dict
