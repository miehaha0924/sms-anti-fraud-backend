from pydantic import BaseModel


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 7200
    user: "UserResponse"


class UserResponse(BaseModel):
    id: int
    username: str
    role: str


class MessageResponse(BaseModel):
    message: str
