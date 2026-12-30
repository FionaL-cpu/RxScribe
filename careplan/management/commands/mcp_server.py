"""python manage.py mcp_server   started by Claude Desktop, see the README"""

from django.core.management.base import BaseCommand

from careplan.mcp_server import mcp


class Command(BaseCommand):
    help = "Serve care plans and lab results to an MCP client over stdin and stdout."

    def handle(self, **options):
        mcp.run(transport="stdio", show_banner=False)
