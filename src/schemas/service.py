from pydantic import BaseModel
from typing import List

class ServiceCandidate(BaseModel):
    service_name:str

    confidence:float
    reasons:List[str]