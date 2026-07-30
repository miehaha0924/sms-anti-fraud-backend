"""Authentication endpoints: login, logout, current user."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import (
    TokenData,
    create_access_token,
    get_current_user,
    verify_password,
)
from app.database import get_session
from app.models import User
from app.schemas.auth import LoginRequest, TokenResponse, UserResponse, MessageResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, session: AsyncSession = Depends(get_session)):
    """Authenticate user and return JWT token."""
    user = await session.scalar(select(User).where(User.username == body.username))
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )
    token = create_access_token({"sub": user.username, "role": user.role})
    return TokenResponse(
        access_token=token,
        expires_in=7200,
        user=UserResponse(id=user.id, username=user.username, role=user.role),
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(current_user: TokenData = Depends(get_current_user)):
    """Logout current user (client should discard token)."""
    return MessageResponse(message="已退出登录")


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: TokenData = Depends(get_current_user)):
    """Get current user info."""
    return UserResponse(username=current_user.username, role=current_user.role, id=0)
