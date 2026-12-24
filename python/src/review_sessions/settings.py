"""Runtime settings, read from environment variables prefixed with ``env_prefix``.

Seeded by template-core: yours.
"""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The sessions domain's identifier rule (domain/models.py IDENTIFIER, MAX_IDENTIFIER and DOTS),
# copied so settings imports no module: a test holds the two equal.
ACTOR_ID = r"^[^\s\x00-\x1f\x7f/?#%\\]+$"
MAX_ACTOR_ID = 128
DOT_SEGMENTS = frozenset({".", ".."})
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._~+/=-]{16,512}")


class TokenActor(BaseModel):
    """Who a bearer token speaks for. Only the server's settings can say this."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    # The domain's rule, so a bad entry fails here, naming the setting.
    id: str = Field(min_length=1, max_length=MAX_ACTOR_ID, pattern=ACTOR_ID)
    kind: Literal["human", "agent"]

    @field_validator("id")
    @classmethod
    def _not_a_dot_segment(cls, value: str) -> str:
        if value in DOT_SEGMENTS:
            msg = "An identifier cannot be . or .."
            raise ValueError(msg)
        return value


class ActorToken(TokenActor):
    """One credential entry: the secret, and the actor it speaks for.

    The secret is a value, never a key, so no validation error or log line can carry it.
    """

    token: SecretStr

    @field_validator("token")
    @classmethod
    def _shape(cls, token: SecretStr) -> SecretStr:
        if not TOKEN_SHAPE.fullmatch(token.get_secret_value()):
            msg = "a token is 16 to 512 characters of A-Z, a-z, 0-9 and ._~+/=-"
            raise ValueError(msg)
        return token


class Settings(BaseSettings):
    """Service configuration: the only place that reads the environment."""

    model_config = SettingsConfigDict(
        env_prefix="REVIEW_SESSIONS_",
        frozen=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: tuple[str, ...] = Field(
        default=(),
        description=(
            "Origins allowed by CORS, as a JSON list. Empty (the default) adds no CORS "
            "middleware: the browser reaches the API through its own origin."
        ),
    )
    actor_tokens: tuple[ActorToken, ...] = Field(
        min_length=1,
        repr=False,
        description=(
            "Required: bearer tokens and the actor each speaks for, as a JSON list, "
            'such as [{"token": "<token>", "id": "ada", "kind": "human"}]. Keep it in the '
            "secret store. Every request's actor comes from this list alone; with none, "
            "startup fails."
        ),
    )

    @model_validator(mode="after")
    def _unique_tokens(self) -> Self:
        if len(self.token_actors()) != len(self.actor_tokens):
            msg = "actor_tokens: each token must be listed once"
            raise ValueError(msg)
        kinds: dict[str, str] = {}
        for entry in self.actor_tokens:
            # Roles and notes are keyed by id alone: one id as two kinds would let an agent
            # token act with a human's roles.
            if kinds.setdefault(entry.id, entry.kind) != entry.kind:
                msg = f"actor_tokens: {entry.id} is listed as both a human and an agent"
                raise ValueError(msg)
        return self

    def token_actors(self) -> dict[str, TokenActor]:
        """The server-side lookup from a token's secret value to its actor."""
        return {
            entry.token.get_secret_value(): TokenActor(id=entry.id, kind=entry.kind)
            for entry in self.actor_tokens
        }
