from src.core.llm import get_chat_llm
from src.prompts.parser import PARSER_PROMPT
from src.schemas.parser import ParsedInput

try:
    llm = get_chat_llm()
    structured = llm.with_structured_output(ParsedInput)
    print(f"Structured output type: {type(structured).__name__}")
    print(f"Has invoke: {hasattr(structured, 'invoke')}")
    print(f"Has __or__: {hasattr(structured, '__or__')}")
    
    chain = PARSER_PROMPT | structured
    print(f"Chain type: {type(chain).__name__}")
    print(f"Chain has invoke: {hasattr(chain, 'invoke')}")
    print("[OK] Pipe chain works!")
except Exception as e:
    print(f"[ERROR] {type(e).__name__}: {e}")
    import traceback
    traceback.print_exc()
