# AutoBotRobot

A Discord bot which exists.
You can add it to your server with this link: https://discordapp.com/oauth2/authorize?&client_id=509849474647064576&scope=bot&permissions=68608

## LLM backends

The AI features (`++ai`, autogollark, autopraise) talk to LLM backends listed in
`config.toml`. Several backends can be configured; they are tried in
health-then-`priority` order, with retries for transient failures and failover to
the next backend otherwise.

Each backend speaks one of five wire formats, picked with `kind` (inferred from
the URL when omitted):

| `kind` | Endpoint | Examples |
| --- | --- | --- |
| `chat` | OpenAI-compatible `/v1/chat/completions` | llama.cpp, vLLM, TabbyAPI, Ollama, OpenRouter, Together, Groq, DeepSeek, Mistral, xAI |
| `responses` | OpenAI `/v1/responses` | OpenAI |
| `anthropic` | Anthropic `/v1/messages` | Anthropic |
| `gemini` | Google `:generateContent` | Google AI Studio |
| `completion` | legacy `/v1/completions` | older local text-completion servers |

```toml
[ai]
own_name = "ABR"
max_len = 4000
prompt_start = "..."       # used as the system prompt, and as the prefix for `completion` backends
# system_prompt = "..."    # optional: system prompt for chat-style backends only
tools = true               # let the model schedule reminders by calling a tool

[[ai.llm_backend]]
base_url = "https://api.anthropic.com/v1"
kind = "anthropic"
model = "claude-opus-5"
api_key_env = "ANTHROPIC_API_KEY"
priority = 10
supports_images = true     # send image attachments to vision-capable models
max_tokens = 1000

[[ai.llm_backend]]
base_url = "http://localhost:8080/v1"   # llama.cpp etc; kind defaults to chat
model = "local-model"
priority = 1
params = { temperature = 0.8 }          # merged into the request body
```

Per-backend keys: `url` or `base_url` (+ `kind`), `model`, `name`, `priority`,
`api_key`/`api_key_env`, `headers`, `params`, `max_tokens`, `timeout`, `retries`,
`supports_system`, `supports_names`, `supports_tools`, `supports_images`, and
`client` (a client-identifying field added to the request body, which strict
endpoints such as OpenAI's reject; defaults to `abr` for `completion` backends
only).

`ai.chat_completions` (a single backend or a list, same format) is used for
autopraise. Autogollark uses `ai.llm_backend` unless
`autogollark.backend_group` names another group, and takes an optional
`autogollark.system_prompt` (`{name}` is substituted).

Prometheus metrics: `abr_llm_backend_success`, `abr_llm_backend_failure`,
`abr_llm_tokens` and `abr_llm_latency_seconds`, all labelled by backend.
