"""Validated facility terms and evidence decisions for credit memos."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .campari import CampariArea, CampariReview
from .credit_assessment import RepaymentCase

ShortText = Annotated[str, Field(min_length=1, max_length=500)]
Money = Annotated[Decimal, Field(max_digits=18, decimal_places=2)]


class MemoInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class FacilityRequest(MemoInput):
    facility_type: Literal["Working-capital revolver", "Term loan", "Overdraft"]
    amount_gbp: Money | None = Field(default=None, gt=0)
    purpose: ShortText
    tenor_months: int | None = Field(default=None, gt=0, le=600, strict=True)
    repayment: ShortText | None = None
    security: ShortText | None = None
    hypothetical: bool = False
    repayment_case: RepaymentCase | None = None
    campari_reviews: dict[CampariArea, CampariReview] = Field(default_factory=dict, max_length=7)


class EvidenceReview(MemoInput):
    status: Literal["confirmed", "excluded", "corrected"]
    reason: ShortText | None = None
    corrected_value: Money | None = None

    @model_validator(mode="after")
    def check_change(self):
        if self.status != "confirmed" and not self.reason:
            raise ValueError("A change or exclusion requires a reason")
        if (self.status == "corrected") != (self.corrected_value is not None):
            raise ValueError("Only a correction supplies a replacement amount in the printed units")
        return self
