import argparse
from getpass import getpass

from app.services.auth import create_user


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or update a local workspace user.")
    parser.add_argument("username")
    parser.add_argument("role", choices=("analyst", "reviewer", "admin"))
    args = parser.parse_args()
    password = getpass("Password: ")
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match.")
    try:
        create_user(args.username, password, args.role)
    except ValueError as error:
        parser.error(str(error))
    print(f"Saved {args.role} account for {args.username}.")


if __name__ == "__main__":
    main()
