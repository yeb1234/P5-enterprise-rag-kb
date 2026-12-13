from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class LoginRequest(BaseModel):
    # 登录用宽松字符串而不是 EmailStr：
    # /auth/bootstrap 造的演示账号是 admin@demo.local，.local 属于保留域名，
    # EmailStr 会直接 422，导致「初始化成功却登不进去」。
    # 注册/建用户（UserCreate）仍然保留 EmailStr 的严格校验。
    email: str = Field(min_length=3, max_length=255)
    password: str
    tenant_slug: str | None = None  # 多租户入口；单租户部署可省略


class UserOut(BaseModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    department_id: uuid.UUID | None
    email: str
    full_name: str
    role: str
    status: str

    model_config = {"from_attributes": True}


class TokenPair(BaseModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    user: UserOut


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    full_name: str = ""
    role: str = "dept_user"
    department_id: uuid.UUID | None = None


class UserPatch(BaseModel):
    full_name: str | None = None
    role: str | None = None
    department_id: uuid.UUID | None = None
    status: str | None = None


class DepartmentCreate(BaseModel):
    name: str
    parent_id: uuid.UUID | None = None


class DepartmentOut(BaseModel):
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None
    path: str
    level: int

    model_config = {"from_attributes": True}


class MeOut(UserOut):
    tenant_name: str | None = None
    department_name: str | None = None
    permissions: list[str] = []

    model_config = {"from_attributes": True}
