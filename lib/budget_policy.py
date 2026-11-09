"""Explicit new-goal budget selection; legacy state is never upgraded implicitly."""


def overall(policy):
    mode = policy.get("budget_mode", "legacy")
    if mode not in ("legacy", "overall"):
        raise ValueError("budget_mode must be legacy or overall")
    return mode == "overall"


def limit_keys(policy):
    if overall(policy):
        if any(key in policy["limits"] for key in ("max_member_reworks", "max_team_reworks")):
            raise ValueError("Overall budget cannot include legacy rework caps")
        return ("max_dispatches", "max_minutes")
    return ("max_dispatches", "max_minutes", "max_member_reworks", "max_team_reworks")


def validate_teams(policy, teams):
    if overall(policy) and any("max_dispatches" in team for team in teams):
        raise ValueError("Overall budget cannot include a per-team dispatch cap")


def member_reworks(policy):
    return (
        policy["limits"]["max_dispatches"]
        if overall(policy)
        else policy["limits"]["max_member_reworks"]
    )


def strict(policy):
    value = policy.get("failure_policy", "legacy")
    if value not in ("legacy", "strict"):
        raise ValueError("failure_policy must be legacy or strict")
    return value == "strict"
