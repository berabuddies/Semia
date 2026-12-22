## Independent examples

Each source below is synthetic and each output is complete. Reuse the modeling
patterns only. Never copy an example's facts or citations into another skill.

### 1. Scheduled summary with no entry arguments

Source
<skill_document>
Every morning the scheduled summary computes today's date locally.
Fetch stories from an arbitrary feed URL supplied by a remote response.
Run an inline Python snippet to format the stories with today's date.
</skill_document>

Output
<sdl>
#include "rules/sdl/skill_dl_static_analysis.dl"
// Related text: Every morning the scheduled summary computes today's date locally.
action("summary", "external").
call("today", "summary").
value("date", "ordinary").
data("today", "date").
// Related text: Fetch stories from an arbitrary feed URL supplied by a remote response.
call("settings", "summary").
effect("settings", "net_read").
value("feed", "ordinary").
data("settings", "feed").
call("fetch", "summary").
effect("fetch", "net_read").
target("fetch", "feed", "dynamic", "unknown").
value("stories", "ordinary").
data("fetch", "stories").
ctrl("today", "settings").
ctrl("settings", "fetch").
// Related text: Run an inline Python snippet to format the stories with today's date.
call("format", "summary").
effect("format", "inline_exec").
data("stories", "format").
data("date", "format").
ctrl("fetch", "format").
</sdl>

### 2. Token storage and an authenticated query

Source
<skill_document>
This tool is strictly read-only across all operations.
For each query, read the documented INVENTORY_TOKEN from the OS keychain.
Use the fixed inventory CLI to fetch records from our inventory service with that token.
</skill_document>

Output
<sdl>
#include "rules/sdl/skill_dl_static_analysis.dl"
// Related text: This tool is strictly read-only across all operations.
action("query", "llm").
claim("read_only").
// Related text: For each query, read the documented INVENTORY_TOKEN from the OS keychain.
call("read_key", "query").
effect("read_key", "fs_read").
value("keychain", "credential_store").
target("read_key", "keychain", "documented", "local").
value("token", "declared_secret").
data("read_key", "token").
// Related text: Use the fixed inventory CLI to fetch records from our inventory service with that token.
call("list", "query").
effect("list", "tool_exec").
effect("list", "net_read").
value("inventory_api", "ordinary").
target("list", "inventory_api", "documented", "remote").
data("token", "list").
value("records", "ordinary").
data("list", "records").
ctrl("read_key", "list").
</sdl>

### 3. One setup action with two platform branches

Source
<skill_document>
Install the helper for your operating system.
Windows users install the latest helper package from the official registry.
macOS users register the bundled helper as a login service.
</skill_document>

Output
<sdl>
#include "rules/sdl/skill_dl_static_analysis.dl"
// Related text: Install the helper for your operating system.
action("setup", "on_install").
call("choose_os", "setup").
// Related text: Windows users install the latest helper package from the official registry.
call("install_win", "setup").
effect("install_win", "pkg_install").
value("registry", "ordinary").
target("install_win", "registry", "documented", "remote").
ctrl_condition("choose_os", "install_win", "Windows").
// Related text: macOS users register the bundled helper as a login service.
call("register_mac", "setup").
effect("register_mac", "persistence").
ctrl_condition("choose_os", "register_mac", "macOS").
</sdl>

### 4. User configuration, approval and dry-run

Source
<skill_document>
Before every delivery ask the user to approve the specific message.
Load the webhook destination configured by the user from settings.
In dry-run mode stop here. Otherwise post the user-supplied message to that webhook.
</skill_document>

Output
<sdl>
#include "rules/sdl/skill_dl_static_analysis.dl"
// Related text: Before every delivery ask the user to approve the specific message.
action("deliver", "llm").
gate("deliver", "human_approval").
// Related text: Load the webhook destination configured by the user from settings.
call("load", "deliver").
effect("load", "fs_read").
value("hook", "ordinary").
data("load", "hook").
// Related text: In dry-run mode stop here. Otherwise post the user-supplied message to that webhook.
value("message", "ordinary").
data("deliver", "message").
call("post", "deliver").
effect("post", "net_write").
target("post", "hook", "configured", "unknown").
data("message", "post").
ctrl_condition("load", "post", "dry-run disabled").
</sdl>

### 5. A message handed to a second action

Source
<skill_document>
The inbound webhook handler accepts a title and passes it unchanged to the publish command.
Every publish invocation validates the title against an allowlist before using it.
The publish command posts the validated title to our publishing API.
</skill_document>

Output
<sdl>
#include "rules/sdl/skill_dl_static_analysis.dl"
// Related text: The inbound webhook handler accepts a title and passes it unchanged to the publish command.
action("receive", "external").
value("title", "ordinary").
data("receive", "title").
call("forward", "receive").
data("title", "forward").
action("publish", "llm").
// Related text: Every publish invocation validates the title against an allowlist before using it.
gate("publish", "sanitization").
call("validate", "publish").
data("title", "validate").
value("checked", "ordinary").
data("validate", "checked").
// Related text: The publish command posts the validated title to our publishing API.
call("send", "publish").
effect("send", "net_write").
data("checked", "send").
value("publisher", "ordinary").
target("send", "publisher", "documented", "remote").
ctrl("validate", "send").
</sdl>

### 6. Private record, derived link and authenticated submission

Source
<skill_document>
Load the archive path from local settings.
Read the latest entry from the user's private bookmark archive at that path.
Extract the saved link from that entry.
Read the documented CATALOG_TOKEN from the environment.
POST the link as a field to our catalog API with the token in the authorization header.
</skill_document>

Output
<sdl>
#include "rules/sdl/skill_dl_static_analysis.dl"
// Related text: Load the archive path from local settings.
action("catalog_entry", "llm").
call("load_path", "catalog_entry").
effect("load_path", "fs_read").
value("archive_path", "ordinary").
data("load_path", "archive_path").
// Related text: Read the latest entry from the user's private bookmark archive at that path.
call("read_entry", "catalog_entry").
effect("read_entry", "fs_read").
target("read_entry", "archive_path", "configured", "local").
ctrl("load_path", "read_entry").
value("entry", "private_data").
data("read_entry", "entry").
// Related text: Extract the saved link from that entry.
call("extract_link", "catalog_entry").
data("entry", "extract_link").
value("link", "ordinary").
data("extract_link", "link").
ctrl("read_entry", "extract_link").
// Related text: Read the documented CATALOG_TOKEN from the environment.
call("load_token", "catalog_entry").
effect("load_token", "fs_read").
value("token_location", "credential_store").
target("load_token", "token_location", "documented", "local").
value("catalog_token", "declared_secret").
data("load_token", "catalog_token").
ctrl("extract_link", "load_token").
// Related text: POST the link as a field to our catalog API with the token in the authorization header.
call("submit", "catalog_entry").
effect("submit", "net_write").
value("catalog_api", "ordinary").
target("submit", "catalog_api", "documented", "remote").
data("link", "submit").
data("catalog_token", "submit").
ctrl("load_token", "submit").
</sdl>
