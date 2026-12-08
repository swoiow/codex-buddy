# External Facts Contract

The Streamable HTTP MCP client is installed with Buddy. Fact retrieval
is enabled only for deployment-configured providers, such as Plan-X or Codatlas.
The application server remains Bee-ASGI. Each provider specifies one
allowlisted tool, a URL and, when required, a credential environment key
in [the configuration](../../config.example.toml). Remote providers need
HTTPS and explicit credentials; loopback HTTP is allowed. The deployment
must ensure tool and credential scope are read-only.

GET `/api/v1/facts` lists providers; POST `/api/v1/facts/{provider}`
accepts bounded JSON arguments. Both require the operator token and
write mode. The adapter applies argument/result size and time limits.
The result contains provider/tool identity, retrieval time, data and a
SHA-256 digest of the encoded data. Raw results are not automatically
stored and do not accept jobs. An operator may independently inspect
the result and cite its reference or digest during
[workflow review](WORKFLOW-CONTRACT.md). Provider interoperability
must be checked with the actual configured MCP server.
