"""CLI: interactive chat + server launcher."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

import click
import uvicorn
from dotenv import load_dotenv
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from .database import init_db, DEFAULT_DB
from .orchestrator import Orchestrator

load_dotenv()
console = Console()
logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

AGENT_COLORS = {
    "catalog_agent":          "cyan",
    "inventory_agent":        "yellow",
    "order_agent":            "green",
    "customer_service_agent": "magenta",
    "marketing_agent":        "blue",
    "analytics_agent":        "red",
}

AGENT_EMOJI = {
    "catalog_agent":          "📦",
    "inventory_agent":        "📊",
    "order_agent":            "🛒",
    "customer_service_agent": "💬",
    "marketing_agent":        "📣",
    "analytics_agent":        "📈",
}


@click.group()
@click.option("--verbose", "-v", is_flag=True)
def main(verbose: bool) -> None:
    """E-Commerce Multi-Agent Platform CLI."""
    if verbose:
        logging.getLogger("ecommerce_agent").setLevel(logging.DEBUG)


@main.command()
@click.option("--db", default=str(DEFAULT_DB), show_default=True, envvar="ECOMMERCE_DB")
@click.option("--api-key", envvar="ANTHROPIC_API_KEY")
def chat(db: str, api_key: Optional[str]) -> None:
    """Start an interactive chat session with the orchestrator."""
    db_path = init_db(db)
    orch = Orchestrator(db_path=db_path, api_key=api_key)

    console.print(Panel.fit(
        "[bold]E-Commerce Multi-Agent Platform[/bold]\n"
        "[dim]7 cooperating AI agents • type [bold]exit[/bold] to quit[/dim]",
        border_style="cyan",
    ))
    console.print()
    _print_agent_legend()
    console.print()

    async def _loop() -> None:
        while True:
            try:
                user_input = console.input("[bold cyan]You >[/bold cyan] ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]Goodbye![/dim]")
                break
            if not user_input:
                continue
            if user_input.lower() in {"exit", "quit", "q"}:
                console.print("[dim]Goodbye![/dim]")
                break

            with console.status("[dim]Thinking…[/dim]", spinner="dots"):
                response, log = await orch.chat(user_input)

            # Show routing — distinguish orchestrator routes from peer calls
            if log:
                for entry in log:
                    if entry.get("peer"):
                        # Peer-to-peer call made inside a specialist agent
                        console.print(f"  [dim]peer ──▶ {entry['agent'].strip()}[/dim]")
                    else:
                        name = entry["agent"]
                        color = AGENT_COLORS.get(name, "white")
                        emoji = AGENT_EMOJI.get(name, "🤖")
                        console.print(f"[dim]Orchestrator ──▶[/dim] [{color}]{emoji} {name}[/]")

            console.print(Panel(Markdown(response), border_style="green", padding=(0, 1)))
            console.print()

    asyncio.run(_loop())


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Use 0.0.0.0 to let other devices connect.")
@click.option("--port", default=8000, show_default=True, type=int)
@click.option("--db", default=str(DEFAULT_DB), show_default=True, envvar="ECOMMERCE_DB")
def serve(host: str, port: int, db: str) -> None:
    """Start the FastAPI HTTP server."""
    os.environ["ECOMMERCE_DB"] = str(init_db(db))
    local = host.lower() in {"localhost", "127.0.0.1", "::1"}
    os.environ["ECOMMERCE_LOCAL_ONLY"] = "1" if local else ""
    if not local:
        console.print("[bold red]Other devices can reach this store, and it has no login.[/bold red]")
    console.print(f"[bold]E-Commerce API[/bold]  http://{host}:{port}")
    console.print(f"[dim]Docs → http://{host}:{port}/docs[/dim]")
    uvicorn.run("ecommerce_agent.api:app", host=host, port=port, reload=False)


@main.command()
@click.option("--db", default=str(DEFAULT_DB), show_default=True, envvar="ECOMMERCE_DB")
def demo(db: str) -> None:
    """Run a scripted demo of all 7 agents."""
    db_path = init_db(db)
    orch = Orchestrator(db_path=db_path)

    scenarios = [
        ("📦 Catalog",    "What gaming laptops do you have under $800? Are there any active discounts?"),
        ("📊 Inventory",  "Which products are running low on stock?"),
        ("🛒 Order",      "I want to order 1 Sony WH-1000XM5 headphones for customer CUST003."),
        ("💬 Support",    "Customer CUST001 says their headphones are crackling. Help them."),
        ("📣 Marketing",  "Create a 25% off promotion for Home & Garden that runs for 10 days."),
        ("📈 Analytics",  "Give me a sales summary and the top 3 best-selling products."),
        ("🎯 Multi-agent","What's in stock in Electronics and what are the total sales for that category?"),
    ]

    async def _run() -> None:
        for emoji_label, question in scenarios:
            console.rule(f"[bold]{emoji_label}[/bold]")
            console.print(f"[bold cyan]Q:[/bold cyan] {question}\n")
            with console.status("[dim]…[/dim]", spinner="dots"):
                response, log = await orch.chat(question)
            if log:
                for entry in log:
                    if entry.get("peer"):
                        console.print(f"  [dim]peer ──▶ {entry['agent'].strip()}[/dim]")
                    else:
                        name = entry["agent"]
                        color = AGENT_COLORS.get(name, "white")
                        console.print(f"[dim]Orch ──▶[/dim] [{color}]{name}[/]")
            console.print(Panel(Markdown(response), border_style="green"))
            console.print()

    asyncio.run(_run())


@main.command()
def agents() -> None:
    """List all specialist agents and their roles."""
    _print_agent_legend(verbose=True)


def _print_agent_legend(verbose: bool = False) -> None:
    table = Table(show_lines=True, box=None)
    table.add_column("Agent", style="bold")
    table.add_column("Role")
    if verbose:
        table.add_column("Key Tools")

    rows = [
        ("📦 catalog_agent",          "Product Catalog Specialist",      "search_products, get_product, get_recommendations"),
        ("📊 inventory_agent",         "Inventory Manager",               "check_stock, update_stock, low_stock_alerts"),
        ("🛒 order_agent",             "Order Processing Specialist",     "create_order, track_order, cancel_order, process_return"),
        ("💬 customer_service_agent",  "Customer Service Representative", "create_ticket, issue_refund, get_faq"),
        ("📣 marketing_agent",         "Marketing & Promotions",          "create_promotion, get_top_sellers, category_performance"),
        ("📈 analytics_agent",         "Business Analytics Specialist",   "sales_summary, top_products, revenue_by_category"),
        ("🎯 orchestrator",            "Multi-Agent Coordinator",         "routes to all specialists, synthesises responses"),
    ]
    for row in rows:
        if verbose:
            table.add_row(*row)
        else:
            table.add_row(row[0], row[1])

    console.print(table)
