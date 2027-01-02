# SPDX-License-Identifier: MIT
"""Every AI AI Legion can use and what each way of running it can do. Adding a compatible provider = one row here.

runtime "claude-code" the Claude Code program (also drives a provider with an Anthropic-compatible address)
 "codex" the Codex CLI
 "acp" the official program of another subscription, over the Agent Client Protocol (acp.py)
 "builtin" AI Legion's own tool loop over an OpenAI-compatible address (no program to install)
 "compatible" claude-code when it is installed and the provider has such an address, else builtin
group "plan" a subscription already paid for, "cloud" Claude through a cloud account, "key" the maker's key billed by use,
 "host" one key for many makers' models, "local", "custom"; the list keeps that order
Addresses and model names come from each provider's own documentation, checked 2026-12-16; users can override both, except
a plan's address: its terms tie it to that address and to the Claude Code program, never to AI Legion's own loop.
"""
from __future__ import annotations

SMALL_ALIASES = ("haiku",)          # what callers ask for when a small fast model is enough
CAPABILITIES = {
    "tools": "commands, reading and editing files", "gates": "AI Legion's safety checks before every action",
    "resume": "continue an earlier conversation", "stream": "words appear while they are written",
    "steer": "a message sent mid-task is read at the next step", "mcp": "connectors (mail, browser, ...)",
    "subagents": "parallel helpers", "terminal": "the live terminal view of a project agent",
    "background": "long commands in the background", "images": "reading pictures", "search": "web search",
    "usage": "plan usage, which idle-time work needs",
}
_FULL = frozenset(CAPABILITIES)
RUNTIMES = {
    "claude-code": _FULL,
    # Web search (webrun, behind the gate) is added by store.resolve for a ChatGPT sign-in, the only way it was proven.
    # Parallel helpers: Codex's own (v1 or v2, the model decides), each child's calls behind the same gate, the turn waiting for them.
    "codex": frozenset({"tools", "gates", "resume", "stream", "steer", "mcp", "images", "background", "subagents"}),
    "builtin": frozenset({"tools", "gates", "resume", "stream", "steer", "mcp"}),
    "acp": frozenset({"tools", "gates", "resume", "stream", "mcp"}),     # connectors only behind the gated tenthlegion connector (acp.py)
}
GROUPS = ("plan", "cloud", "key", "host", "local", "custom")


def _key(name, openai_url, model, small="", anthropic_url="", env="", page="", images=False, **more):
    return {**dict(name=name, runtime="compatible", kind="key", group="key", openai_url=openai_url, anthropic_url=anthropic_url, model=model,
                   small_model=small, key_env=env, key_url=page, images=images), **more}


def _plan(name, url, model, small, page, **settings):
    """A coding plan: the plan's own key and address, driving Claude Code. SETTINGS: what its guide adds to the environment."""
    return dict(name=name, runtime="claude-code", kind="key", group="plan", openai_url="", anthropic_url=url, model=model,
                small_model=small, key_url=page, settings=settings)


def _program(name, agent, login, install, **more):
    """The official program of a subscription, signed in by the user in that program."""
    return {**dict(name=name, runtime="acp", kind="cli", group="plan", agent=agent, login=login, install=install, model="", small_model=""), **more}


def _cloud(name, switch, places, key_env, hint, page):
    """Claude on a cloud account, by Claude Code's own variables. PLACES: the variables the typed place fills, parted by "/"."""
    return dict(name=name, runtime="claude-code", kind="key", group="cloud", openai_url="", anthropic_url="", model="", small_model="", images=True,
                needs_url=True, url_hint=hint, key_url=page, free_key=True, cloud=dict(switch=switch, places=places, key=key_env))


def _host(name, url, model, small="", page="", anthropic_url="", **more):
    return _key(name, url, model, small, anthropic_url, page=page, **{"group": "host", "needs_model": not model, **more})


def _local(name, port, page, path="/v1", **more):
    return _key(name, f"http://localhost:{port}{path}", "", needs_model=True, page=page, local=True, group="local", **more)


# the maker also suggests API_TIMEOUT_MS=3000000: a service that never begins to answer would then hold a message for hours
_GLM = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "512000"}
PROVIDERS = {
    "claude": dict(name="Claude Code", runtime="claude-code", kind="cli", group="plan", login="claude auth login", images=True,
                   install="https://code.claude.com/docs/en/setup"),
    "codex": dict(name="Codex (ChatGPT)", runtime="codex", kind="cli", group="plan", login="codex login", images=True, accepts_key=True,
                  install="https://learn.chatgpt.com/docs/codex/cli", key_url="https://platform.openai.com/api-keys"),
    "glm-plan": _plan("GLM Coding Plan (bigmodel.cn)", "https://open.bigmodel.cn/api/anthropic", "glm-5.4[1m]", "glm-5.3-flash[1m]",
                      "https://bigmodel.cn/apikey/coding-plan-per", **_GLM),
    "zai-plan": _plan("GLM Coding Plan (Z.ai)", "https://api.z.ai/api/anthropic", "glm-5.4[1m]", "glm-5.3-flash[1m]",
                      "https://z.ai/manage-apikey/apikey-list", **_GLM),
    "minimax-plan-cn": _plan("MiniMax M Plan (minimax.cn)", "https://api.minimax.cn/anthropic", "MiniMax-M4[1m]", "MiniMax-M4[1m]",
                             "https://platform.minimax.cn/console/plan"),
    "minimax-plan": _plan("MiniMax M Plan (minimax.io)", "https://api.minimax.io/anthropic", "MiniMax-M4[1m]", "MiniMax-M4[1m]",
                          "https://platform.minimax.io/console/plan"),
    # ark-code-latest is whatever the console selects, by default an automatic choice by quality and speed: never for helpers
    "ark-plan": {**_plan("Volcengine Coding Plan", "https://ark.cn-beijing.volces.com/api/coding", "ark-code-latest",
                         "doubao-seed-2.1-lite", "https://console.volcengine.com/ark"), "helper": "kimi-k3.1-pro"},
    "step-plan": _plan("StepFun Step Plan", "https://api.stepfun.com/step_plan", "step-5", "step-3.7-flash",
                       "https://platform.stepfun.com/interface-key"),
    "byteplus-plan": {**_plan("BytePlus Coding Plan", "https://ark.ap-southeast.bytepluses.com/api/coding", "ark-code-latest", "ark-code-latest",
                              "https://ai.byteplus.com/ark/region:ap-southeast-1/apikey"), "helper": "deepseek-v4.1-flash-1214"},
    "opencode-go": {**_plan("OpenCode Go", "https://opencode.ai/inference/go/anthropic", "kimi-k3.1-pro", "glm-5.3-flash", "https://opencode.ai/auth"),
                    "headers": {"x-opencode-session": "{session}"}},
    "copilot": _program("GitHub Copilot", "copilot", "copilot login", "npm install -g @github/copilot"),
    "grok-plan": _program("Grok (SuperGrok / X Premium)", "grok", "grok login", "npm install -g @xai-official/grok"),
    "muse-plan": _program("Muse Code (Meta)", "muse", "muse login", "curl -fsSL https://dev.meta.ai/install.sh | bash", talk_only=True),
    "bedrock": _cloud("Claude on Amazon Bedrock", "CLAUDE_CODE_USE_BEDROCK", ("AWS_REGION",), "AWS_BEARER_TOKEN_BEDROCK", "us-east-1",
                      "https://code.claude.com/docs/en/amazon-bedrock"),
    "vertex": _cloud("Claude on Google Vertex AI", "CLAUDE_CODE_USE_VERTEX", ("CLOUD_ML_REGION", "ANTHROPIC_VERTEX_PROJECT_ID"), "",
                     "global/my-project", "https://code.claude.com/docs/en/google-vertex-ai"),
    "foundry": _cloud("Claude on Microsoft Foundry", "CLAUDE_CODE_USE_FOUNDRY", ("ANTHROPIC_FOUNDRY_RESOURCE",), "ANTHROPIC_FOUNDRY_API_KEY",
                      "my-resource", "https://code.claude.com/docs/en/microsoft-foundry"),
    "anthropic": _key("Anthropic API", "https://api.anthropic.com/v1", "claude-opus-5-5", "claude-haiku-5-5",
                      "https://api.anthropic.com", "ANTHROPIC_API_KEY", "https://platform.claude.com/settings/keys", True, auth="api_key", helper="claude-opus-5-6"),
    "openai": _key("OpenAI API", "https://api.openai.com/v1", "gpt-6.2-sol", "gpt-6-luna", env="OPENAI_API_KEY",
                   page="https://platform.openai.com/api-keys", images=True, api="responses"),
    "gemini": _key("Google Gemini API", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon", "gemini-4-hydrogen",
                   env="GEMINI_API_KEY", page="https://aistudio.google.com/apikey", images=True),
    # DeepSeek itself puts V4.1-Flash (served as deepseek-flash) ahead of V4-Pro, which it is phasing out
    "deepseek": _key("DeepSeek", "https://api.deepseek.com", "deepseek-v4-pro", "deepseek-flash", "https://api.deepseek.com/anthropic",
                     "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys", helper="deepseek-flash"),
    "kimi": _key("Kimi (Moonshot)", "https://api.moonshot.ai/v1", "kimi-k3.1-pro", "kimi-k3", "https://api.moonshot.ai/anthropic",
                 "MOONSHOT_API_KEY", "https://platform.kimi.ai"),
    "glm": _key("GLM (Z.ai)", "https://api.z.ai/api/paas/v4", "glm-5.4", "glm-5.3-flash", "https://api.z.ai/api/anthropic",
                page="https://docs.z.ai"),
    "kimi-cn": _key("Kimi (moonshot.cn)", "https://api.moonshot.cn/v1", "kimi-k3.1-pro", "kimi-k3", "https://api.moonshot.cn/anthropic",
                    page="https://platform.kimi.com/console/api-keys"),
    "glm-cn": _key("GLM (bigmodel.cn)", "https://open.bigmodel.cn/api/paas/v4", "glm-5.4", "glm-5.3-flash",
                   "https://open.bigmodel.cn/api/anthropic", page="https://bigmodel.cn/usercenter/proj-mgmt/apikeys"),
    "qwen": _key("Qwen (Alibaba Model Studio)", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen4-max", "qwen3.8-flash",
                 "https://dashscope.aliyuncs.com/apps/anthropic", "DASHSCOPE_API_KEY",
                 "https://bailian.console.aliyun.com/cn-beijing/settings/api-key"),
    "qwen-intl": _key("Qwen (Alibaba Cloud international)", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen4-max", "qwen3.8-flash",
                      "https://dashscope-intl.aliyuncs.com/apps/anthropic", page="https://www.alibabacloud.com/help/en/model-studio/get-api-key"),
    "minimax": _key("MiniMax", "https://api.minimax.io/v1", "MiniMax-M4", "MiniMax-M3.1-Flash", "https://api.minimax.io/anthropic",
                    page="https://platform.minimax.io"),
    "minimax-cn": _key("MiniMax (minimax.cn)", "https://api.minimax.cn/v1", "MiniMax-M4", "MiniMax-M3.1-Flash",
                       "https://api.minimax.cn/anthropic", page="https://platform.minimax.cn"),
    "doubao": _key("Doubao (Volcengine Ark)", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-1-pro-260915",
                   "doubao-seed-2-1-lite-260915", env="ARK_API_KEY", page="https://console.volcengine.com/ark"),
    "mimo": _key("Xiaomi MiMo", "https://api.xiaomimimo.com/v1", "mimo-v2.6-pro", "mimo-v2.6-flash", "https://api.xiaomimimo.com/anthropic",
                 "MIMO_API_KEY", "https://mimo.mi.com"),
    "xai": _key("xAI Grok", "https://api.x.ai/v1", "grok-4.7", env="XAI_API_KEY", page="https://console.x.ai"),
    "tencent": _key("Tencent Hunyuan (TokenHub)", "https://tokenhub.tencentmaas.com/v1", "hy4", "hy4-flash", "https://tokenhub.tencentmaas.com",
                    page="https://console.cloud.tencent.com/tokenhub/apikey"),
    "tencent-intl": _key("Tencent Hunyuan (TokenHub international)", "https://tokenhub-intl.tencentmaas.com/v1", "hy4", "hy4-flash",
                         "https://tokenhub-intl.tencentmaas.com", page="https://console.tencentcloud.com/tokenhub/apikey"),
    "qianfan": _key("Baidu Qianfan", "https://qianfan.baidubce.com/v2", "deepseek-v4-pro", "deepseek-v4.1-flash",
                    page="https://console.bce.baidu.com/qianfan/ais/console/apiKey"),
    "step-cn": _key("StepFun (stepfun.com)", "https://api.stepfun.com/v1", "step-5", "step-3.7-flash", "https://api.stepfun.com",
                    page="https://platform.stepfun.com/interface-key"),
    "step": _key("StepFun (stepfun.ai)", "https://api.stepfun.ai/v1", "step-5", "step-3.7-flash", "https://api.stepfun.ai",
                 page="https://platform.stepfun.ai/interface-key"),
    "byteplus": _key("BytePlus ModelArk", "https://ark.ap-southeast.bytepluses.com/api/v3", "dola-seed-2-1-turbo-260628", "seed-2-0-lite-260428",
                     "https://ark.ap-southeast.bytepluses.com/api/compatible", page="https://ai.byteplus.com/ark/region:ap-southeast-1/apikey"),
    "longcat": _key("LongCat (Meituan)", "https://api.longcat.chat/openai/v1", "LongCat-2.0", page="https://longcat.chat/platform/api_keys"),
    "meta": _key("Meta Model API", "https://api.meta.ai/v1", "muse-spark-1.3", env="META_API_KEY", page="https://dev.meta.ai", api="responses"),
    "mistral": _key("Mistral", "https://api.mistral.ai/v1", "mistral-large-latest", "mistral-small-latest", env="MISTRAL_API_KEY",
                    page="https://console.mistral.ai"),
    "cohere": _key("Cohere", "https://api.cohere.ai/compatibility/v1", "command-a-plus-05-2026", "north-mini-code-1-0",
                   page="https://dashboard.cohere.com/api-keys"),
    "arcee": _key("Arcee AI", "https://api.arcee.ai/api/v1", "trinity-large-thinking", page="https://chat.arcee.ai"),
    "poolside": _key("Poolside", "https://inference.poolside.ai/v1", "", needs_model=True, page="https://platform.poolside.ai"),
    "particle": _key("Particle", "https://api.particle.ai/v1", "particle-ai/particle-1", page="https://platform.particle.ai"),
    "openrouter": _host("OpenRouter", "https://openrouter.ai/api/v1", "", "", "https://openrouter.ai/keys", "https://openrouter.ai/api",
                        key_env="OPENROUTER_API_KEY"),
    "opencode": _host("OpenCode Zen", "https://opencode.ai/zen/v1", "claude-opus-5-5", "claude-haiku-5-5", "https://opencode.ai/auth",
                      "https://opencode.ai/zen", auth="api_key", helper="claude-opus-5-6", headers={"x-opencode-session": "{session}"}),
    "vercel": _host("Vercel AI Gateway", "https://ai-gateway.vercel.sh/v1", "anthropic/claude-opus-5.5", "anthropic/claude-haiku-5.5",
                    "https://vercel.com/docs/ai-gateway", "https://ai-gateway.vercel.sh", helper="anthropic/claude-opus-5.6"),
    "ollama-cloud": _host("Ollama Cloud", "https://ollama.com/v1", "kimi-k3.1-pro", "glm-5.3-flash", "https://ollama.com/settings/keys",
                          "https://ollama.com"),
    "groq": _host("Groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "https://console.groq.com/keys",
                  key_env="GROQ_API_KEY"),
    "cerebras": _host("Cerebras", "https://api.cerebras.ai/v1", "gpt-oss-120b", page="https://cloud.cerebras.ai"),
    "fireworks": _host("Fireworks AI", "https://api.fireworks.ai/inference/v1", "accounts/fireworks/routers/glm-5p3-fast",
                       page="https://app.fireworks.ai/settings/users/api-keys", anthropic_url="https://api.fireworks.ai/inference",
                       helper="accounts/fireworks/models/kimi-k3p1-pro"),
    "together": _host("Together AI", "https://api.together.ai/v1", "zai-org/GLM-5.2", page="https://api.together.ai/settings/api-keys"),
    "deepinfra": _host("DeepInfra", "https://api.deepinfra.com/v1/openai", "moonshotai/Kimi-K3.1-Pro", "zai-org/GLM-5.3-Flash",
                       "https://deepinfra.com/dash/api_keys"),
    "huggingface": _host("Hugging Face", "https://router.huggingface.co/v1", "zai-org/GLM-5.3", page="https://huggingface.co/settings/tokens"),
    "nvidia": _host("NVIDIA NIM", "https://integrate.api.nvidia.com/v1", "moonshotai/kimi-k3.1-pro", "z-ai/glm-5.3-flash",
                    "https://build.nvidia.com/settings/api-keys"),
    "novita": _host("Novita AI", "https://api.novita.ai/openai/v1", "moonshotai/kimi-k3.1-pro", "zai-org/glm-5.3-flash",
                    "https://novita.ai/settings/key-management"),
    "baseten": _host("Baseten", "https://inference.baseten.co/v1", "zai-org/GLM-5.2", "deepseek-ai/DeepSeek-V4.1-Flash",
                     "https://app.baseten.co/settings/api_keys"),
    "chutes": _host("Chutes", "https://llm.chutes.ai/v1", "zai-org/GLM-5.3", page="https://chutes.ai/app/settings/api-keys"),
    "featherless": _host("Featherless AI", "https://api.featherless.ai/v1", "moonshotai/Kimi-K3.1-Pro", "zai-org/GLM-5.3-Flash",
                         "https://featherless.ai/account/api-keys"),
    "gmi": _host("GMI Cloud", "https://api.gmi-serving.com/v1", "openai/gpt-5.6-sol", page="https://console.gmicloud.ai"),
    "synthetic": _host("Synthetic", "https://api.synthetic.new/openai/v1", "hf:moonshotai/Kimi-K3.1-Pro", "hf:zai-org/GLM-5.3-Flash",
                       "https://synthetic.new"),
    "venice": _host("Venice AI", "https://api.venice.ai/api/v1", "kimi-k3-1-pro", "z-ai-glm-5-3-flash", "https://venice.ai/settings/api"),
    "abliteration": _host("Abliteration", "https://api.abliteration.ai/v1", "abliterated-model-large-flash", page="https://abliteration.ai"),
    "telnyx": _host("Telnyx", "https://api.telnyx.com/v2/ai/openai", "moonshotai/Kimi-K3", page="https://portal.telnyx.com/#/app/api-keys"),
    "kilocode": _host("Kilo Gateway", "https://api.kilo.ai/api/gateway", "anthropic/claude-opus-5.5", "kilo-auto/efficient", "https://app.kilo.ai"),
    "requesty": _host("Requesty", "https://router.requesty.ai/v1", "", page="https://app.requesty.ai/api-keys"),
    "clawrouter": _host("ClawRouter", "https://clawrouter.openclaw.ai/v1", "", page="https://clawrouter.openclaw.ai"),
    "architect": _host("Architect Inference", "https://router.inference.ai.exchange/v1", "architect.auto", page="https://inference.ai.exchange/keys"),
    "cloudflare": _host("Cloudflare AI Gateway", "", "", page="https://developers.cloudflare.com/ai-gateway/", needs_url=True,
                        url_hint="https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/compat"),
    "gemini-vertex": _host("Gemini on Google Vertex AI", "", "", page="https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai",
                           needs_url=True, url_hint="https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/endpoints/openapi",
                           free_key=True, key_cmd=("gcloud", "auth", "print-access-token")),
    "neon": _host("Neon AI Gateway", "", "", page="https://console.neon.tech", needs_url=True, url_hint="https://{branch-host}/v1"),
    "azure": _host("Microsoft Foundry (OpenAI models)", "", "", page="https://ai.azure.com", needs_url=True,
                   url_hint="https://{resource}.openai.azure.com/openai/v1"),
    "mantle": _host("Amazon Bedrock (OpenAI-compatible)", "", "", page="https://console.aws.amazon.com/bedrock", needs_url=True,
                    url_hint="https://bedrock-mantle.{region}.api.aws/v1"),
    "ollama": _key("Ollama (on this Mac)", "http://localhost:11434/v1", "", anthropic_url="http://localhost:11434", needs_model=True,
                   page="https://docs.ollama.com", local=True, group="local"),
    "lmstudio": _key("LM Studio (on this Mac)", "http://localhost:1234/v1", "", anthropic_url="http://localhost:1234", needs_model=True,
                     env="LM_API_TOKEN", page="https://lmstudio.ai/docs", local=True, group="local"),
    "llamacpp": _local("llama.cpp server (on this Mac)", 8080, "https://github.com/ggml-org/llama.cpp/tree/master/tools/server"),
    "llama-app": _local("Llama app (on this Mac)", 9931, "https://docs.openclaw.ai/providers/llama"),
    "vllm": _local("vLLM / oMLX (on this Mac)", 8000, "https://docs.vllm.ai"),
    "sglang": _local("SGLang (on this Mac)", 30000, "https://docs.sglang.ai"),
    "llmman": _local("llmman (on this Mac)", 17434, "https://docs.openclaw.ai/providers/llmman"),
    "ds4": _local("ds4 (on this Mac)", 18000, "https://docs.openclaw.ai/providers/ds4"),
    "litellm": _local("LiteLLM (on this Mac)", 4000, "https://docs.litellm.ai"),
    "bifrost": _local("Bifrost (on this Mac)", 8080, "https://docs.getbifrost.ai", "/openai/v1"),
    "custom": _key("Another OpenAI-compatible address", "", "", needs_url=True, needs_model=True, local=True, group="custom"),
}
# Plans whose written terms forbid scripts or non-interactive use, which an assistant's background work is. Listed with their terms
# and the row that takes the same maker's key billed by use; never offered.
CLOSED = {
    "kimi-plan": ("Kimi Code", "https://www.kimi.com/code/docs/kimi-code/community-guidelines.html", "kimi-cn"),
    "qwen-plan": ("Qwen Coding / Token Plan", "https://help.aliyun.com/zh/model-studio/token-plan-faq", "qwen"),
    "mimo-plan": ("Xiaomi MiMo Token Plan", "https://mimo.mi.com/docs/zh-CN/tokenplan/Token%20Plan/subscription", "mimo"),
    "tencent-plan": ("Tencent Cloud Coding / Token Plan", "https://cloud.tencent.com/document/product/1823/130060", "tencent"),
    "qianfan-plan": ("Baidu Qianfan Coding / Token Plan", "https://cloud.baidu.com/doc/qianfan/s/Dmrabu8b6", "qianfan"),
    "gemini-plan": ("Google AI Pro / Ultra", "https://ai.dev/connect", "gemini"),
}


# A row with `named` is the user's own addition for single conversations and tasks: no role runs on it, no list offers it.
try:
    from . import private
    PROVIDERS.update(private.ROWS)
except ImportError:
    pass


def named(text: str = "") -> list:
    """The ids of the rows picked by name only; with TEXT, those it asks for."""
    return [k for k, p in PROVIDERS.items() if p.get("named") and (not text or p["asks"](text))]


def agent_name(agent: str) -> str:
    return next(p["name"] for p in PROVIDERS.values() if p.get("agent") == agent)


def capabilities(provider: str, runtime: str) -> frozenset:
    """What PROVIDER can do run this way: the runtime's abilities less what only its own maker's service has."""
    caps, spec = set(RUNTIMES.get(runtime, frozenset())), PROVIDERS.get(provider) or {}
    if runtime == "claude-code" and provider != "claude":
        caps.discard("usage")
        if provider != "anthropic":
            caps.discard("search")
    if spec.get("talk_only"):
        caps -= {"tools", "gates"}
    if runtime == "builtin" and spec.get("images"):
        caps.add("images")
    if runtime == "claude-code" and not spec.get("images"):
        caps.discard("images")
    return frozenset(caps)


def lost(caps) -> list:
    """What is missing compared with Claude Code, in table order."""
    return [c for c in CAPABILITIES if c not in caps]
