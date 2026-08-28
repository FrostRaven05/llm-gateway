import pytest
from pydantic import ValidationError

from app.contracts import TicketDecision


def test_ticket_decision_enforces_action_specific_fields():
    routed = TicketDecision(action="route_to_team", team="billing")
    asked = TicketDecision(action="ask_user", question="What is the order id?")

    assert routed.team == "billing"
    assert asked.question == "What is the order id?"
    with pytest.raises(ValidationError):
        TicketDecision(action="route_to_team", question="Which team?")
    with pytest.raises(ValidationError):
        TicketDecision(action="ask_user", team="billing")
