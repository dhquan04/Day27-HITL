"""Run one checkpointed LangGraph workflow without Streamlit."""

from uuid import uuid4

from graph import create_initial_state, graph


thread_id = str(uuid4())
config = {"configurable": {"thread_id": thread_id}}
state = create_initial_state(
    customer_id="CUST-DEMO",
    total_operating_income=50_000,
    churn_probability=0.10,
    session_id=thread_id,
)

result = graph.invoke(state, config)
print(result)
