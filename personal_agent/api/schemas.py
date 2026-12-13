from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
Source = Literal["demo", "archive", "arxiv"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Goal(Input):
    kind: Literal["general", "weekly"] = "weekly"
    scope: str = Field(default="", max_length=500)
    topic: Text
    session: Text = "main"
    zone: Text = "Asia/Shanghai"
    due: int | None = None
    question: Text | None = None
    sources: list[Source] = Field(
        default_factory=lambda: ["demo"], min_length=1, max_length=3
    )
    budget: int = Field(default=60, ge=2, le=500)


class Edit(Input):
    version: int
    topic: Text | None = None
    scope: str | None = Field(default=None, max_length=500)
    period_scope: str | None = Field(default=None, max_length=500)
    blocked: bool | None = None


class Schedule(Input):
    at: int = Field(ge=0, lt=32503680000)
    interval: int = Field(default=0, ge=0, le=31536000)
    text: Text
    goal: Text | None = None


class ScheduleEdit(Input):
    version: int
    at: int | None = Field(default=None, ge=0, lt=32503680000)
    interval: int | None = Field(default=None, ge=0, le=31536000)
    text: Text | None = None
    enabled: bool | None = None


class Trigger(Input):
    goal: Text
    source: Source
    keyword: Text
    event_type: Text = "paper"
    window: int = Field(default=300, ge=0, le=86400)
    early: bool = True
    expires: int | None = None


class Toggle(Input):
    version: int
    enabled: bool


class Clue(Input):
    source: Source
    event_type: Text = "paper"
    paper: Annotated[str, StringConstraints(pattern=r"^[^|]{1,200}$")]
    revision: int = Field(ge=1, default=1)
    important: bool = False
    title: Text
    occurred: int


class Answer(Input):
    answer: Text


class Memory(Input):
    text: Text
    goal: Text | None = None
    origin: Text = "user"
    expires: int | None = None


class MemoryEdit(Input):
    version: int
    text: Text | None = None
    enabled: bool | None = None


class Listener(Input):
    enabled: bool
    version: int
    grant: int
    summarize: bool = False
    review: bool = False
    bodies: bool = False


class Grant(Input):
    enabled: bool
    version: int
    scope: str


class Chat(Input):
    timezone: Text = "Asia/Shanghai"
    tools: Literal[
        "none", "web", "device", "mail", "zotero", "obsidian", "personal_github"
    ] = "web"
    session: Text
    message: Text
    goal: Text | None = None


class Appointment(Input):
    title: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    start: int = Field(ge=0, lt=32503680000)
    end: int = Field(ge=0, lt=32503680000)
    notes: str = Field(default="", max_length=1000)
    remind: bool = False


class AppointmentEdit(Appointment):
    version: int


class Binding(Input):
    op: Literal["bind", "test", "retest", "unbind"]
    version: int
    user: str = Field(default="", max_length=254)
    secret: str = Field(default="", max_length=500, repr=False)


class Decision(Input):
    action: Literal["accept", "dismiss", "complete"]
    index: int = Field(ge=0, lt=5)
    appointment: str | None = None
    version: int | None = None
