"""OTel span attribute name constants.

GenAI semantic conventions (spec: opentelemetry.io/docs/specs/semconv/gen-ai/)
plus custom llm_obs.* attributes for cost and retrieved context.
"""

# --- GenAI semantic conventions ---
GEN_AI_SYSTEM = "gen_ai.system"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_REQUEST_MAX_TOKENS = "gen_ai.request.max_tokens"
GEN_AI_REQUEST_TEMPERATURE = "gen_ai.request.temperature"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"

# --- Custom llm_obs attributes ---
LLM_OBS_COST_USD = "llm_obs.cost_usd"
LLM_OBS_ROUTE = "llm_obs.route"
LLM_OBS_PROMPT = "llm_obs.prompt"
LLM_OBS_COMPLETION = "llm_obs.completion"
LLM_OBS_RETRIEVED_CONTEXT = "llm_obs.retrieved_context"
LLM_OBS_LATENCY_MS = "llm_obs.latency_ms"

# --- GenAI semantic conventions (additional) ---
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"

# --- Cost, latency and request-level quality ---
LLM_OBS_COST_INR = "llm_obs.cost_inr"
LLM_OBS_COST_MICRO_USD = "llm_obs.cost_micro_usd"  # int, usable by tail sampling
LLM_OBS_TTFT_MS = "llm_obs.ttft_ms"
LLM_OBS_QUESTION = "llm_obs.question"  # always scrubbed and truncated
LLM_OBS_ANSWER_OUTCOME = "llm_obs.answer.outcome"
LLM_OBS_ANSWER_GROUNDING = "llm_obs.answer.grounding"

# --- Retrieval ---
RAG_TOP_SCORE = "rag.top_score"
RAG_LOW_RELEVANCE = "rag.low_relevance"
RAG_DOCUMENTS_COUNT = "rag.documents.count"
RAG_DOCUMENT_IDS = "rag.document_ids"

# --- Prompt ---
PROMPT_VERSION = "prompt.version"
PROMPT_LENGTH = "prompt.length_chars"

# --- MCP tool calls ---
MCP_CALLS = "mcp.calls"
MCP_DUPLICATE_CALLS = "mcp.duplicate_calls"
MCP_TOOL_NAME = "mcp.tool.name"
MCP_ATTEMPT = "mcp.attempt"
MCP_FINGERPRINT = "mcp.call.fingerprint"
MCP_RESULT_FOUND = "mcp.tool.result.found"
