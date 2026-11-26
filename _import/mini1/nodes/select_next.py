def select_next(state, config=None):
    q = list(state.get("queue") or [])
    if not q:
        return {"current_id": None}
    return {"current_id": q[0], "queue": q[1:]}
