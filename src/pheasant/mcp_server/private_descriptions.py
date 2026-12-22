PRIVATE_TOOLS: dict[str, str] = {
    "default_knowledge_base": (
        "Read or set your default knowledge base: the one every upload lands in\n"
        "when no knowledge base is named. With no arguments it returns the\n"
        "current one. knowledge_base names an existing one; create with name\n"
        "makes a new one you own (visibility defaults to private). Same as\n"
        "GET/PUT /me/default-knowledge-base."
    ),
    "set_visibility": (
        "Make a knowledge base, folder or document private or shared. target is\n"
        "knowledge_base (visibility: private, owner, members or everyone),\n"
        "folder or document (source, path, private: true|false). Private content\n"
        "is readable only by its owner, Admins included, enforced by forced row\n"
        "security; PRIVATE_NEEDS_ROW_SECURITY when the region runs without it.\n"
        "Every change is audited."
    ),
}
