from src.state.incident_state import IncidentState

def already_completed(state:IncidentState, node_name:str)-> bool:
    completed = state.get("completed_nodes",[])
    flat = []
    for item in completed:
        if isinstance(item,list):
            flat.extend(item)
        else:
            flat.append(item)
    
    return node_name in flat



def mark_completed(state:IncidentState, node_name:str)-> list[str]:
    completed = state.get("completed_nodes",[])
    flat = []

    for item in completed:
        if isinstance(item,list):
            flat.extend(item)
        else:
            flat.append(item)
    if node_name not in flat:
        flat.append(node_name)
    return flat