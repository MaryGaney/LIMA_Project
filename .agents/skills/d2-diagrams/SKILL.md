---
name: d2-diagrams
description: >-
  Expert in D2 declarative diagramming language. Creates, refines, and compiles
  diagrams including nested subgraphs, container blocks (e.g. residual connections,
  MoE routing, distributed systems), sequence diagrams, and architecture maps.
  Use PROACTIVELY whenever creating or editing D2 diagrams or visual system architectures.
---

# D2 Diagramming Skill

D2 (Declarative Diagramming) is a modern diagramming language that turns text into clear, elegant diagrams with automatic layout, clean nesting, and customizable styling.

---

## 1. D2 MCP Server & CLI Tools

- **CLI Executable**: `C:\Users\gorengor\.gemini\bin\d2.exe` (also on `PATH`)
- **MCP Server Binary**: `C:\Users\gorengor\.gemini\bin\d2-mcp.exe`
- **MCP Config File**: `~/.gemini/config/mcp_config.json`

### Compiling via CLI
```powershell
d2 input.d2 output.svg
d2 --theme 200 input.d2 output.svg    # 200 is Cool Classics (dark)
d2 --layout elk input.d2 output.svg   # Use ELK layout engine
```

### Available MCP Tools
When the D2 MCP server is connected:
- `compile-d2`: Validates D2 syntax and structure before rendering.
- `render-d2`: Compiles D2 code or file path to SVG/PNG/ASCII.
- `fetch_d2_cheat_sheet`: Fetches quick reference on shapes, connections, and styles.

---

## 2. Core D2 Patterns & Syntax Guide

### Basic Connections & Directions
```d2
direction: right # right, left, down, up

client -> server: HTTP Request {
  style.stroke: "#0288d1"
  style.bold: true
}
server -> database: Query
database -> server: Results
server -> client: Response
```

### Shapes & Icons
```d2
user: User { shape: person }
api: API Gateway { shape: hexagon }
app: Service { shape: package }
db: Database { shape: cylinder }
queue: Message Broker { shape: queue }
cloud: AWS / GCP { shape: cloud }
```

### Deeply Nested Subgraphs & Containers
Containers cleanly isolate sub-systems without crossing wires:

```d2
direction: right

vpc: Cloud Infrastructure {
  style.fill: "#f8f9fa"
  
  ingress: Ingress Controller {
    shape: hexagon
  }
  
  cluster: Kubernetes Cluster {
    style.fill: "#e3f2fd"
    
    frontend: Web App (3 Replicas) {
      shape: package
    }
    backend: API Service (5 Replicas) {
      shape: package
    }
    
    frontend -> backend: Internal RPC
  }
  
  db_cluster: Data Tier {
    primary: Primary DB { shape: cylinder; style.fill: "#c8e6c9" }
    replica: Read Replica { shape: cylinder; style.fill: "#e8f8f5" }
    primary -> replica: Replication { style.stroke-dash: 3 }
  }

  ingress -> cluster.frontend: Route /
  cluster.backend -> db_cluster.primary: Write
  cluster.backend -> db_cluster.replica: Read
}
```

### AI / Neural Architecture (Residual Connections & MoE Routing)
```d2
direction: down

input: Token Embeddings { shape: document }

layer_norm_1: LayerNorm { shape: oval }
attn: Multi-Head Attention {
  shape: rectangle
  style.fill: "#ede7f6"
}
add_1: Add & Residual { shape: circle }

layer_norm_2: LayerNorm { shape: oval }

moe_block: Mixture of Experts (MoE) Layer {
  style.fill: "#fff3e0"
  
  router: Top-2 Gating Router { shape: diamond }
  
  expert_1: Expert 1 (FFN) { shape: package }
  expert_2: Expert 2 (FFN) { shape: package }
  expert_3: Expert 3 (FFN) { shape: package }
  expert_4: Expert 4 (FFN) { shape: package }
  
  router -> expert_1: Weight 1
  router -> expert_2: Weight 2
  router -> expert_3: (Inactive) { style.stroke-dash: 4; style.opacity: 0.4 }
  router -> expert_4: (Inactive) { style.stroke-dash: 4; style.opacity: 0.4 }
}

add_2: Add & Residual { shape: circle }
output: Next Layer { shape: document }

# Main flow
input -> layer_norm_1 -> attn -> add_1
add_1 -> layer_norm_2 -> moe_block.router
moe_block.expert_1 -> add_2
moe_block.expert_2 -> add_2
add_2 -> output

# Residual skip connections
input -> add_1: Skip Connection {
  style.stroke: "#d32f2f"
  style.stroke-dash: 3
}
add_1 -> add_2: Skip Connection {
  style.stroke: "#d32f2f"
  style.stroke-dash: 3
}
```

### Sequence Diagrams
```d2
shape: sequence_diagram

Client: Client { shape: person }
Auth: Auth0 / IdP
API: Backend API
DB: User DB

Client -> Auth: 1. Login Request
Auth -> Client: 2. JWT Token
Client -> API: 3. Fetch Profile (Bearer Token)
API -> Auth: 4. Validate Public Key / Signature
API -> DB: 5. Query user data
DB -> API: 6. User record
API -> Client: 7. JSON Profile
```

---

## 3. Best Practices

1. **Explicit Directions**: Always define `direction: right` or `direction: down` depending on layout width vs depth.
2. **Descriptive Containers**: Group related nodes in logical containers to avoid wire collisions.
3. **Consistent Color Palettes**:
   - Primary / Ingress: `#e1f5fe` (Light Blue)
   - Services / Logic: `#ede7f6` (Light Purple)
   - Databases / Storage: `#e8f5e9` (Light Green)
   - Warnings / Alarms: `#ffebee` (Light Red)
4. **SVG Embedding**: For reports and artifacts, compile D2 to `.svg` and embed directly using markdown.
