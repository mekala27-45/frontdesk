from frontdesk_mcp.server import create_server

from scripts.mcp_demo import build_demo_service


def main() -> None:
    create_server(build_demo_service(), enable_writes=True).run()


if __name__ == "__main__":
    main()
