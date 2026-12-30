"""Local PageIndex-style document parser.
Parses architecture markdown into a tree (sections → subsections → content),
then searches the tree to find the most relevant section for a query.
"""

import re
import json
from pathlib import Path
from src.core.llm import invoke_bedrock_raw


class DocNode:
    def __init__(self, title: str, level: int, content: str = "", parent=None):
        self.title = title
        self.level = level
        self.content = content
        self.children: list["DocNode"] = []
        self.parent = parent

    def full_path(self) -> str:
        parts = []
        node = self
        while node:
            parts.append(node.title)
            node = node.parent
        return " > ".join(reversed(parts))

    def subtree_text(self, max_depth: int = 2) -> str:
        lines = [f"{'#' * self.level} {self.title}", self.content.strip()]
        if max_depth > 0:
            for child in self.children:
                lines.append(child.subtree_text(max_depth - 1))
        return "\n\n".join(l for l in lines if l)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "level": self.level,
            "children": [c.to_dict() for c in self.children],
            "content_preview": self.content[:200] + "..." if len(self.content) > 200 else self.content,
        }


def parse_markdown_tree(md_text: str) -> DocNode:
    root = DocNode("Document Root", 0)
    current_node = root
    current_content_lines = []
    heading_re = re.compile(r"^(#{1,6})\s+(.+)$")

    for line in md_text.split("\n"):
        match = heading_re.match(line)
        if match:
            if current_content_lines:
                current_node.content += "\n".join(current_content_lines)
                current_content_lines = []

            level = len(match.group(1))
            title = match.group(2).strip()

            parent = current_node
            while parent.level >= level and parent.parent:
                parent = parent.parent

            new_node = DocNode(title, level, parent=parent)
            parent.children.append(new_node)
            current_node = new_node
        else:
            current_content_lines.append(line)

    if current_content_lines:
        current_node.content += "\n".join(current_content_lines)

    return root


def _collect_all_nodes(root: DocNode) -> list[DocNode]:
    nodes = []
    def walk(node):
        if node.level > 0:
            nodes.append(node)
        for c in node.children:
            walk(c)
    walk(root)
    return nodes


def _build_toc(root: DocNode) -> str:
    lines = []
    def walk(node, indent=0):
        if node.level > 0:
            lines.append(f"{'  ' * indent}- [{node.level}] {node.title}")
        for c in node.children:
            walk(c, indent + (1 if node.level > 0 else 0))
    walk(root)
    return "\n".join(lines)


def search_tree(root: DocNode, query: str) -> str:
    toc = _build_toc(root)
    all_nodes = _collect_all_nodes(root)
    title_map = {n.title: n for n in all_nodes}

    prompt = f"""Given this document table of contents:

{toc}

User query: "{query}"

Return a JSON array of the section titles (exact match) most relevant to the query. 
Return at most 3 titles. Example: ["Section A", "Section B"]
Return ONLY the JSON array, nothing else."""

    raw = invoke_bedrock_raw(prompt)

    try:
        picked = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", raw, re.DOTALL)
        picked = json.loads(m.group()) if m else []

    if not picked:
        return "No relevant sections found in the architecture document."

    results = []
    for title in picked:
        node = title_map.get(title)
        if node:
            results.append(f"📍 {node.full_path()}\n\n{node.subtree_text(max_depth=2)}")

    return "\n\n---\n\n".join(results) if results else "Sections referenced but not found in tree."


_doc_tree = None


def get_doc_tree() -> DocNode:
    global _doc_tree
    if not _doc_tree:
        doc_dir = Path(__file__).parent.parent / "auto-doc-generator" / "output"
        md_files = list(doc_dir.glob("*.md"))
        if not md_files:
            raise FileNotFoundError(f"No .md files found in {doc_dir}")
        md_text = md_files[0].read_text(encoding="utf-8")
        _doc_tree = parse_markdown_tree(md_text)
    return _doc_tree


def search_architecture_doc(query: str) -> str:
    tree = get_doc_tree()
    return search_tree(tree, query)


# ── Repo PageIndex ──


def build_repo_tree(file_paths: list[str], repo_name: str) -> DocNode:
    """Build a PageIndex tree from a list of repo file paths.
    Groups files by directory structure: repo > folder > file.
    """
    root = DocNode(repo_name, 0)
    dir_nodes: dict[str, DocNode] = {}

    for fp in sorted(file_paths):
        parts = fp.strip("/").split("/")
        # Build directory chain
        for i in range(len(parts) - 1):
            dir_path = "/".join(parts[: i + 1])
            if dir_path not in dir_nodes:
                parent_path = "/".join(parts[:i]) if i > 0 else None
                parent = dir_nodes[parent_path] if parent_path else root
                node = DocNode(parts[i], parent.level + 1, parent=parent)
                parent.children.append(node)
                dir_nodes[dir_path] = node

        # Add file as leaf node
        filename = parts[-1]
        parent_path = "/".join(parts[:-1]) if len(parts) > 1 else None
        parent = dir_nodes[parent_path] if parent_path else root
        file_node = DocNode(filename, parent.level + 1, content=fp, parent=parent)
        parent.children.append(file_node)

    return root


def search_repo_tree(root: DocNode, query: str, max_files: int = 5) -> list[str]:
    """Search a repo tree using PageIndex-style TOC navigation.
    Returns list of file paths most relevant to the query.
    """
    toc = _build_toc(root)
    all_nodes = _collect_all_nodes(root)
    # Only leaf nodes (files) have content set to their full path
    file_nodes = {n.title: n for n in all_nodes if n.content and "/" in n.content}
    # Also map by full path for directory-level matches
    dir_nodes = {n.title: n for n in all_nodes if not n.content or "/" not in n.content}

    prompt = f"""Given this repository file tree:

{toc}

User query: "{query}"

Which files are most relevant to investigate this query?
Return a JSON array of the exact file names (leaf nodes only, max {max_files}).
Prefer files with patterns like: .service., .controller., .gateway., .module., .handler., .guard., .middleware., .resolver.
Return ONLY the JSON array."""

    raw = invoke_bedrock_raw(prompt, max_tokens=500)

    try:
        picked = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", raw, re.DOTALL)
        picked = json.loads(m.group()) if m else []

    # Resolve file names to full paths
    results = []
    for name in picked:
        if name in file_nodes:
            results.append(file_nodes[name].content)
        else:
            # Try matching by full path or partial match
            for n in all_nodes:
                if n.content and (n.content == name or n.content.endswith(name)):
                    results.append(n.content)
                    break

    return results[:max_files]


# Cache repo trees per service (memory + disk)
_repo_trees: dict[str, DocNode] = {}
_CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "service_profiles"


def _tree_to_json(node: DocNode) -> dict:
    return {
        "title": node.title,
        "level": node.level,
        "content": node.content,
        "children": [_tree_to_json(c) for c in node.children],
    }


def _tree_from_json(data: dict, parent=None) -> DocNode:
    node = DocNode(data["title"], data["level"], data.get("content", ""), parent=parent)
    node.children = [_tree_from_json(c, parent=node) for c in data.get("children", [])]
    return node


def _cache_path(service_name: str) -> Path:
    svc_dir = _CACHE_DIR / service_name
    svc_dir.mkdir(parents=True, exist_ok=True)
    return svc_dir / "repo_tree.json"


def _toc_cache_path(service_name: str) -> Path:
    svc_dir = _CACHE_DIR / service_name
    svc_dir.mkdir(parents=True, exist_ok=True)
    return svc_dir / "repo_tree.toc"


def _generate_description(service_name: str, toc: str) -> str:
    """Ask the LLM to write a one-line description of the service from its file tree."""
    prompt = (
        f"Based on this file tree of the '{service_name}' repository, "
        f"write a single concise sentence describing what this service does.\n\n"
        f"{toc[:3000]}\n\nReturn ONLY the description sentence, nothing else."
    )
    try:
        return invoke_bedrock_raw(prompt, max_tokens=100).strip()
    except Exception:
        return ""


def get_repo_tree(service_name: str, file_paths: list[str] = None) -> DocNode | None:
    # 1. Memory cache
    if service_name in _repo_trees:
        return _repo_trees[service_name]

    # 2. Disk cache
    disk = _cache_path(service_name)
    if disk.exists():
        try:
            data = json.loads(disk.read_text(encoding="utf-8"))
            tree = _tree_from_json(data)
            _repo_trees[service_name] = tree
            return tree
        except (json.JSONDecodeError, KeyError):
            disk.unlink(missing_ok=True)

    # 3. Build fresh (needs file_paths)
    if not file_paths:
        return None

    tree = build_repo_tree(file_paths, service_name)
    _repo_trees[service_name] = tree
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # Persist tree JSON
    disk.write_text(json.dumps(_tree_to_json(tree), indent=2), encoding="utf-8")

    # Persist TOC as plain text for fast retrieval
    toc = _build_toc(tree)
    _toc_cache_path(service_name).write_text(toc, encoding="utf-8")

    # Auto-generate and store description back into service_repos.json
    _persist_description(service_name, toc)

    return tree


def _persist_description(service_name: str, toc: str) -> None:
    """Generate a description from the TOC and write it into service_repos.json."""
    try:
        from src.integrations.gitlab.gitlab import _load_service_map, add_service_repo, get_repo_for_service
        config = get_repo_for_service(service_name)
        if not config or config.get("description"):
            return  # already has a description, skip
        description = _generate_description(service_name, toc)
        if description:
            add_service_repo(
                service_name,
                config["repo_url"],
                branch=config.get("branch", "main"),
                src_path=config.get("src_path", ""),
                description=description,
            )
    except Exception:
        pass  # never block the main flow


def get_cached_toc(service_name: str) -> str | None:
    """Return the cached TOC string for a service if available."""
    toc_path = _toc_cache_path(service_name)
    if toc_path.exists():
        return toc_path.read_text(encoding="utf-8")
    # Rebuild from tree if tree cache exists
    tree = get_repo_tree(service_name)
    if tree:
        toc = _build_toc(tree)
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        toc_path.write_text(toc, encoding="utf-8")
        return toc
    return None


def invalidate_repo_tree(service_name: str):
    _repo_trees.pop(service_name, None)
    _cache_path(service_name).unlink(missing_ok=True)
    _toc_cache_path(service_name).unlink(missing_ok=True)
