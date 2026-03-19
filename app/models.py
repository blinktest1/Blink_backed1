"""
Pydantic models for all request/response schemas.
Covers user, compat, webhook, and shared data structures.
"""

from typing import Any, Optional

from pydantic import BaseModel, Field


# ─── Shared / Nested Models ──────────────────────────────────────────────────


class StrengthItem(BaseModel):
    """A single strength or blind spot entry."""
    label: str = Field(..., description="2-4 word label")
    text: str = Field(..., description="1 sentence description")


class ProfileObject(BaseModel):
    """Profile object embedded in init and submit responses (tech spec §5.11)."""
    one_line: str = Field(..., description="One-line description, <20 words")
    description: str = Field(..., description="2-3 paragraph description")
    love_letter: str = Field(..., description="3-5 paragraph love letter ending with — Blink")
    depth: float = Field(..., ge=0.0, le=1.0)
    guard: float = Field(..., ge=0.0, le=1.0)
    heat: float = Field(..., ge=0.0, le=1.0)
    heal: float = Field(..., ge=0.0, le=1.0)
    read_score: float = Field(..., ge=0.0, le=1.0)
    strengths: list[StrengthItem] = Field(..., min_length=3, max_length=3)
    blind_spots: list[StrengthItem] = Field(..., min_length=3, max_length=3)
    soul_match_mbti: str = Field(..., description="Best match MBTI type")
    soul_match_name: str = Field(..., description="Poetic name for the match")
    soul_match_reason: str = Field(..., description="One-line reason, <20 words")
    eq_score: int = Field(..., ge=60, le=98, description="EQ display score")
    same_type_pct: float = Field(..., description="Percentage of same type, e.g. 0.028")


# ─── User Endpoints ──────────────────────────────────────────────────────────


class UserInitRequest(BaseModel):
    """POST /api/user/init request body."""
    ref: Optional[str] = Field(None, description="Referrer's Telegram user_id as string")
    lang: str = Field("en", description="Language code: en or ru")


class UserInitResponseNew(BaseModel):
    """Response for new users (no profile yet)."""
    user_id: int
    has_result: bool = False
    blink_code: Optional[str] = None
    pending_report_id: Optional[str] = None
    free_submits_used: int = 0


class UserInitResponseExisting(BaseModel):
    """Response for users with existing profile."""
    user_id: int
    has_result: bool = True
    blink_code: str
    mbti: str
    attachment: str
    gender: str
    zodiac: str
    current_status: str
    emotion: str
    lang: str
    poetic_name: str
    archetype: str = ""
    monologue: str
    eq_score: int
    profile: ProfileObject
    free_submits_used: int
    pending_report_id: Optional[str] = None
    pending_code_a: Optional[str] = None
    pending_code_b: Optional[str] = None


class UserSubmitRequest(BaseModel):
    """POST /api/user/submit request body."""
    gender: str = Field(..., description="male / female / other")
    birth_year: int = Field(..., ge=1920, le=2020, description="Birth year")
    zodiac: str = Field(..., description="User-selected zodiac sign")
    rel_history: int = Field(..., ge=0, le=3, description="Slider index: 0=zero, 1=one_two, 2=three_five, 3=six_plus")
    current_status: str = Field(..., description="single / casual / relationship / complicated")
    emotion: str = Field(..., description="joy / anxiety / melancholy / numbness")
    quiz_answers: list[int] = Field(..., min_length=10, max_length=13, description="10-13 integers, each 1-5")
    lang: str = Field("en", description="Language code: en or ru")


class UserSubmitResponse(BaseModel):
    """POST /api/user/submit response."""
    blink_code: str
    mbti: str
    attachment: str
    poetic_name: str
    archetype: str = ""
    monologue: str
    eq_score: int
    profile: ProfileObject


class UserLookupResponse(BaseModel):
    """GET /api/user/lookup response."""
    blink_code: str
    mbti: str
    attachment: str
    poetic_name: str


class RetestInvoiceResponse(BaseModel):
    """POST /api/user/retest-invoice response."""
    invoice_link: str


# ─── Compat Endpoints ────────────────────────────────────────────────────────


class CompatInvoiceRequest(BaseModel):
    """POST /api/compat/invoice request body."""
    code_a: str = Field(..., description="Initiator's BLINK code")
    code_b: str = Field(..., description="Target's BLINK code")


class CompatInvoiceResponse(BaseModel):
    """POST /api/compat/invoice response."""
    invoice_link: str
    report_id: str


class GrowthEdge(BaseModel):
    """A growth edge / friction scenario in compat report."""
    title: str = ""
    trigger: str
    suggestion: str


class LoveLanguages(BaseModel):
    """Love languages comparison in compat report."""
    person_a: str
    person_b: str
    match_note: str


class CompatReportObject(BaseModel):
    """Full compatibility report content (tech spec §4.3)."""
    compat_score: int = Field(..., ge=18, le=98)
    pairing_name: str
    dim_emotional: int = Field(..., ge=0, le=100)
    dim_communication: int = Field(..., ge=0, le=100)
    dim_growth: int = Field(..., ge=0, le=100)
    dim_intimacy: int = Field(..., ge=0, le=100)
    core_energy: str
    growth_edges: list[GrowthEdge]
    love_languages: LoveLanguages
    letter: str
    generated_at: str


class CompatStatusResponse(BaseModel):
    """GET /api/compat/status/:id response."""
    status: str
    report: Optional[CompatReportObject] = None


class CompatRetryRequest(BaseModel):
    """POST /api/compat/retry request body."""
    report_id: str


class CompatRetryResponse(BaseModel):
    """POST /api/compat/retry response."""
    status: str = "generating"


class CompatHistoryItem(BaseModel):
    """Single item in compat history list."""
    report_id: str
    code_a: str
    code_b: str
    pairing_name: Optional[str] = None
    compat_score: Optional[int] = None
    created_at: str
    status: str


class CompatHistoryResponse(BaseModel):
    """GET /api/compat/history response."""
    history: list[CompatHistoryItem]


# ─── GPT Output Schemas ──────────────────────────────────────────────────────


class GPTProfileCoreOutput(BaseModel):
    """Fast profile payload used for first-screen render (no love letter)."""
    love_persona: str = ""
    love_persona_sub: str = ""
    one_line: str
    monologue: str
    description: str
    soul_match_reason: str
    strengths: list[StrengthItem]
    blind_spots: list[StrengthItem]


class GPTProfileOutput(GPTProfileCoreOutput):
    """Full profile output with long-form love letter."""
    love_letter: str


class CompatDimensions(BaseModel):
    """AI-suggested dimension scores for hybrid scoring."""
    chemistry: Optional[int] = None
    emotional_sync: Optional[int] = None
    resonance: Optional[int] = None
    synergy: Optional[int] = None


class GPTCompatOutput(BaseModel):
    """Expected JSON output from GPT compat report generation."""
    pairing_name: str = ""
    core_energy: str
    growth_edges: list[GrowthEdge]
    love_languages: LoveLanguages
    letter: str
    tags: list[str] = []
    dimensions: Optional[CompatDimensions] = None
    peak_duration_days: Optional[int] = None
    peak_comment: str = ""


# ─── Error Responses ─────────────────────────────────────────────────────────


class ErrorResponse(BaseModel):
    """Generic error response."""
    error: str
    detail: Optional[str] = None


class PaymentRequiredResponse(BaseModel):
    """402 response when free submits exhausted."""
    require_payment: bool = True
    free_submits_used: int
