def render_report(selection):
    articles = selection["articles"]
    if articles:
        body = [
            f"{i}. {a['title']} - {a['url']} - {a['published_at']}"
            for i, a in enumerate(articles, 1)
        ]
    else:
        body = ["No articles."]
    lines = ["# Articles", ""] + body + [
        "",
        f"rejected: {selection['rejected']}",
        f"duplicates: {selection['duplicates']}",
    ]
    return "\n".join(lines) + "\n"
