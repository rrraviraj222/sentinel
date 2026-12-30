from pydantic import BaseModel
from typing import Literal


class RCAQualityGrade(BaseModel):
    decision:Literal[
        "sufficient",
        "needs_more_evidence",
        "low_confidence",
        "not_answerable"
    ]

    reasoning : str
    confidence: Literal["high","medium","low"]