import argparse
import json
from pathlib import Path

from app.core.workspace_store import load_state, save_state, transaction
from app.services.auth import load_users
from app.services.conversation_memory import session_key


def main() -> None:
    parser = argparse.ArgumentParser(description="Assign one legacy conversation to an existing user.")
    parser.add_argument("source", type=Path)
    parser.add_argument("owner")
    args = parser.parse_args()
    if not any(user["username"] == args.owner for user in load_users()):
        parser.error("The selected owner does not exist.")
    messages = json.loads(args.source.read_text(encoding="utf-8"))
    if not isinstance(messages, list) or not messages or not all(
        isinstance(message, dict)
        and message.get("role") in {"user", "assistant"}
        and isinstance(message.get("content"), str)
        and isinstance(message.get("created_at"), str)
        for message in messages
    ):
        parser.error("The file does not contain valid conversation messages.")
    key = session_key(args.owner, args.source.stem)
    with transaction() as db:
        if load_state(db, key):
            parser.error("The account already has a conversation with this ID.")
        save_state(db, key, messages)
    print(f"Imported {len(messages)} messages.")


if __name__ == "__main__":
    main()
