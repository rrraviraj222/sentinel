from typing import Literal

InvestigationRoute = Literal[
    "wait",
    "collect_findings",
]

def faltten_completed(completed) -> set[str]:
    result = set()

    for item in completed or []:
        if isinstance(item,list):
            for sub in item:
                if isinstance(sub,list):
                    result.update(sub)
                else:
                    result.add(sub)
        else:
            result.add(item)
    return result

def investigation_router(state: dict) -> InvestigationRoute:
    try:
        completed = faltten_completed(state.get("completed_nodes", []))

        required = {
            "gcp",
            "k8s",
            "code"
        }

        if required.issubset(completed):
            return "collect_findings"

        return "wait"
    except OSError:
        return "wait"