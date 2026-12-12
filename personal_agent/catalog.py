"""Product-defined read-only integrations. Device discovery cannot extend this set."""

MCP_SERVICES = {
    "zotero": ("Zotero", ("zotero_search_items", "zotero_get_item_metadata")),
    "obsidian": ("Obsidian", ("search_notes", "read_note")),
}
