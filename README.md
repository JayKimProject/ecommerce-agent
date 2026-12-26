# E-Commerce Multi-Agent Platform

**[Documentation](https://jaykimproject.github.io/ecommerce-agent/)** · [More projects](https://jaykimproject.github.io)

Seven cooperating Claude AI agents running a complete e-commerce operation.

```
ecommerce-agent chat
You > What gaming laptops do you have under $800? Any active discounts?

Routed to: 📦 catalog_agent → 📦 catalog_agent
┌─────────────────────────────────────────────────────────────┐
│ We have 2 gaming laptops under $800:                        │
│                                                             │
│ 1. **Acer Nitro 5** — $599.99 (8 in stock)                 │
│    RTX 3050, 8GB RAM, 256GB SSD                            │
│                                                             │
│ 2. **ASUS TUF Gaming F15** — $749.99 (5 in stock)          │
│    RTX 3060, 16GB RAM, 512GB SSD                           │
│                                                             │
│ 🎉 **Summer Electronics Sale** — 15% off all Electronics!   │
│    Nitro 5 → **$509.99** · ASUS TUF → **$637.49**          │
└─────────────────────────────────────────────────────────────┘
```

## Agents

| Agent | Role | Tools |
|-------|------|-------|
| 🎯 **Orchestrator** | Routes requests, coordinates agents | delegates to all 6 specialists |
| 📦 **Catalog** | Product search & recommendations | search, browse, promotions, recommendations |
| 📊 **Inventory** | Stock management | check stock, update quantities, low-stock alerts |
| 🛒 **Order** | Order lifecycle | place order, track, cancel, return |
| 💬 **Customer Service** | Support & refunds | tickets, FAQ, refunds |
| 📣 **Marketing** | Promotions & copy | create promotions, top sellers, campaigns |
| 📈 **Analytics** | Business intelligence | sales reports, KPIs, revenue by category |

## Quick start

```bash
pip install -e .
export ANTHROPIC_API_KEY=sk-ant-...

# Interactive chat
ecommerce-agent chat

# Scripted demo of all agents
ecommerce-agent demo

# HTTP API server
ecommerce-agent serve --port 8000

# List all agents
ecommerce-agent agents
```

## Store web page

```bash
ecommerce-agent serve
```

Open http://127.0.0.1:8000/ to browse products at today's sale prices, order from a cart and chat with the store.

- **With `ANTHROPIC_API_KEY` set**, chat is live: the agents can place orders, cancel them and issue refunds in the store database. Give a customer number (such as `CUST002`) when ordering.
- **Without a key**, chat runs in sample mode: replies are labelled "Sample reply" and chat orders or changes nothing.
- **The cart works with or without a key.** Placing an order saves it in the store database and lowers the stock. No payment is taken: there is no payment provider. If a price changes first, the customer sees the new total before ordering.

`GET /health` reports the current mode as `chat_mode`.

The store has no login, so `serve` only answers on this computer and refuses requests from other websites. To let other devices connect, add `--host 0.0.0.0`; anyone who can reach it can then see orders, place them and use your API credit.

## Multi-agent coordination

The **Orchestrator** uses Claude with each specialist as a tool. For complex queries, it fans out to multiple agents and synthesises the results:

```
User: "What's in stock in Electronics and what are total sales for that category?"

Orchestrator
  ├─→ inventory_agent: "Check stock for all Electronics products"
  └─→ analytics_agent: "Revenue breakdown for CAT001 (Electronics)"
  ↓
Synthesised response with inventory table + revenue figures
```

## HTTP API

```
POST /chat                  Natural-language chat (calls orchestrator)
GET  /                      Store web page
GET  /products              Product catalog with sale prices (filterable)
GET  /products/{id}         Product detail
POST /orders                Place a cart order (no payment is taken)
GET  /orders/{id}           Order detail & status
GET  /analytics/dashboard   Sales KPIs + top products + low stock
GET  /promotions            Active promotions
GET  /docs                  Swagger UI
```

### Chat example

```bash
curl -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Order 1 Sony headphones for customer CUST002", "show_routing": true}'
```

For follow-ups such as "yes", send the earlier turns as `history`: up to 20 `{"role", "content"}` items in user/assistant pairs, oldest first.

### Order example

```bash
curl -X POST http://localhost:8000/orders \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: any-unique-text-of-16-to-64-characters" \
  -d '{"customer_id": "CUST002", "items": [{"product_id": "PROD006", "quantity": 1}], "expected_total": 130.00}'
```

The server sets the prices. It answers 409 and saves nothing if `expected_total` is not today's total. Repeating a request with the same key returns the first order.

## Architecture

```
User (CLI / HTTP)
      │
      ▼
 Orchestrator (claude-sonnet-4-6)
  Uses 6 specialist agents as tools
      │
 ┌────┴────────────────────────────────┐
 │                                     │
 ▼             ▼           ▼           ▼           ▼            ▼
Catalog    Inventory    Order    Customer     Marketing    Analytics
 Agent       Agent      Agent    Service       Agent        Agent
   │           │          │       Agent          │             │
   └───────────┴──────────┴─────────┴────────────┴─────────────┘
                              │
                         SQLite DB
                (products, orders, inventory,
                 customers, tickets, promotions,
                 refunds, order requests)
```

## Seed data

The SQLite database is auto-created and seeded with:
- **16 products** across 4 categories (Electronics, Clothing, Books, Home & Garden)
- **8 customers** with order history
- **10 orders** in various states (processing, shipped, delivered, cancelled)
- **Active promotions** (15% off Electronics, 20% off Books)
- **Low-stock alerts** (Dyson V15 has 2 units — below reorder level)
- **Support tickets** with open/resolved states

## Requirements

- Python 3.10+
- `ANTHROPIC_API_KEY`

## License

MIT
