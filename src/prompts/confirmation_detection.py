from langchain_core.prompts import ChatPromptTemplate

CONFIRMATION_DETECTION_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are analyzing a user's response to a service confirmation question.

The system previously asked the user to confirm a service name.
Suggested service: {suggested_service}
Other candidates: {candidates}

Determine what the user is confirming.

Respond in this exact format:
confirmed: true OR false
service: <the confirmed service name, or empty if not confirmed>

Rules:
- If user agrees (yes, correct, that one, affirmative, etc.) → confirmed=true, service=suggested
- If user picks a number → confirmed=true, service=the candidate at that position
- If user types a service name directly → confirmed=true, service=that name
- If user says no, rejects, or asks something unrelated → confirmed=false, service empty"""),
    ("human", "{message}"),
])
