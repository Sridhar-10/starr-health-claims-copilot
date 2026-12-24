from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class EvalClaimRequest(BaseModel):
    """Evaluation-hook submission.

    The field names follow the project handoff (``claim_id``,
    ``policy_number``, file URLs, ``network`` flag).  The original brief was
    not available when this was written, so the URL list also accepts the
    aliases ``files``, ``documents`` and ``urls``.
    """

    model_config = ConfigDict(extra="ignore")

    claim_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.\-]+$")
    policy_number: str = Field(min_length=1, max_length=100)
    file_urls: list[str] = Field(
        min_length=1,
        max_length=20,
        validation_alias=AliasChoices("file_urls", "files", "documents", "urls"),
    )
    network: bool | None = None


class EvalClaimAccepted(BaseModel):
    claim_id: str
    status: str
    status_url: str
