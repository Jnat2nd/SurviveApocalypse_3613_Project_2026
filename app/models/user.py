from typing import Optional

from pydantic import EmailStr
from sqlmodel import Field, SQLModel


class UserBase(SQLModel):
    username: str = Field(index=True, unique=True)
    email: EmailStr = Field(index=True, unique=True)
    password: str
    role: str = ""
    display_name: Optional[str] = None
    profile_picture: Optional[str] = None
    student_id: Optional[str] = None
    provisional: int = 0


class User(UserBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
