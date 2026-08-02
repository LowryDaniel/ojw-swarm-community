# Examples

- `first-read-packet.json` is a valid, bounded read-only v3 packet. It makes
  no external request unless you change its declared capabilities.
- `native-run-record.example.json` is the minimum evidence shape for the
  optional, manually started native-versus-OJW comparison session.

Use the packet through `python3 -m scripts.community dispatch`, not by
changing an installed Codex or Claude runtime. See the repository README.
