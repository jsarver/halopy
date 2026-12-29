from halopy.api.core import list_record
from halopy.api.paths import  Agent, Team, Roles, Toplevel
from halopy.api.models import UnameSection


def create_agent(agent_id, **kwargs):
    agent = UnameSection(agent_id=agent_id, **kwargs).__dict__
    return agent


def add_agents_to_team(client, team_id, agents):
    """Adds agents to a team"""
    team = client.get(Team, id=team_id, includedetails=True).json()
    ag_ids = [a['agent_id'] for a in team['agents']]
    for a in agents:
        if a['id'] not in ag_ids:
            team['agents'].append(a)
    print(f"adding agents to team {team['name']}")
    client.create(Team, json=[team])


def add_teams_to_agent(client, agent_id, teams,default_team=None):
    """Adds teams to an agent"""
    agent = client.get(Agent, id=agent_id, includedetails=True).json()
    agent['teams'] = teams
    if default_team:
        agent['team'] = default_team
    client.create(Agent, json=[agent])


def set_team_depts_agent_depts(client):
    # get list of all the teams
    team_list = client.list(Team, showall=True).json()

    department_payload = [
        {"type": 1, "organisation_id": "1", "agent_department": True, "id": f"{team["department_id"]}"} for team in
        team_list]
    # updating department 1 at a time, seems to work better
    for dept in department_payload:
        print(f"setting dept:{dept} to an agent dept")
        client.create(Toplevel, json=[dept])


def get_agentlist(client, page_size=50):
    """Return every agent, fetching page_size at a time."""
    return list_record(client, Agent, showall=True, page_size=page_size)


def get_role(client, role_id, includedetails=True, **kwargs):
    #returns the role using the roleid
    return client.get(Roles, id=role_id, includedetails=includedetails)


