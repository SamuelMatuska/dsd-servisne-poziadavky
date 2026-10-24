"""Vstupné modely a validácia – spoločné pre JSON API aj HTML formuláre."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

Priority = Literal["nizka", "stredna", "vysoka"]
Status = Literal["nova", "riesi_sa", "vyriesena"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class TicketCreate(BaseModel):
    title: Title
    description: str = Field(default="", max_length=5000)
    priority: Priority = "stredna"
    status: Status = "nova"
    assignee: str = Field(default="", max_length=100)


class TicketUpdate(BaseModel):
    """Čiastočná úprava: pošlú sa len polia, ktoré sa menia."""
    title: Title | None = None
    description: str | None = Field(default=None, max_length=5000)
    priority: Priority | None = None
    status: Status | None = None
    assignee: str | None = Field(default=None, max_length=100)
