from pydantic import BaseModel,Field
from typing import Any,Dict,List,Optional

class AgentFinding(BaseModel):
    agent:str

    summary:str

    confidence:float=0.0
    
    evidence:List[Dict[str,Any]]=Field(default_factory=list)

    recommended_next_step:Optional[str]= None

