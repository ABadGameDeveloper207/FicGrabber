"""A tiny fake AO3 work (2 chapters) for offline tests of the whole-work lookup."""
import re

META = """
<div class="wrapper"><dl class="work meta group">
<dt class="rating tags">Rating:</dt><dd class="rating tags"><ul class="commas"><li><a class="tag" href="/tags/G">General Audiences</a></li></ul></dd>
<dt class="warning tags">Warnings:</dt><dd class="warning tags"><ul class="commas"><li><a class="tag" href="/tags/w">No Archive Warnings Apply</a></li></ul></dd>
<dt class="fandom tags">Fandom:</dt><dd class="fandom tags"><ul class="commas"><li><a class="tag" href="/tags/f">Test Fandom</a></li></ul></dd>
<dt class="freeform tags">Additional Tags:</dt><dd class="freeform tags"><ul class="commas"><li><a class="tag" href="/tags/x">Fluff</a></li></ul></dd>
<dt class="language">Language:</dt><dd class="language" lang="en">English</dd>
<dt class="stats">Stats:</dt><dd class="stats"><dl class="stats"><dt class="published">Published:</dt><dd class="published">2020-01-01</dd>
<dt class="status">Completed:</dt><dd class="status">2020-01-02</dd><dt class="words">Words:</dt><dd class="words">120</dd>
<dt class="chapters">Chapters:</dt><dd class="chapters">2/2</dd></dl></dd></dl></div>
<div class="preface group"><h2 class="title heading">My Test Story</h2><h3 class="byline heading"><a rel="author" href="/users/Bob/pseuds/Bob">Bob</a></h3>
<div class="summary module"><h3 class="heading">Summary:</h3><blockquote class="userstuff"><p>A tiny summary.</p></blockquote></div></div>
"""
NAV_LINK = '<li class="share"><a href="/works/123/share">Share</a></li>'
def page(full, adult=False):
    chapters = ""
    n = 2 if full else 1
    for i in range(1, n + 1):
        chapters += ('<div id="chapter-%d" class="chapter"><div class="chapter preface group"><h3 class="title">Chapter %d</h3></div>'
                     '<div class="userstuff module" role="article"><h3 class="landmark heading" id="work">Chapter Text</h3><p>Text of chapter %d.</p></div></div>') % (i, i, i)
    if adult:
        return ("<html><body><p>This work could have adult content. If you proceed you have agreed that you are willing to see such content.</p>"
                "<a href='/works/123?view_adult=true'>Proceed</a></body></html>")
    nav = '<ul class="work navigation actions">' + NAV_LINK + ('<li class="chapter bychapter"><a href="/works/123/chapters/11">Chapter by Chapter</a></li>' if full else '<li class="chapter entire"><a href="?view_full_work=true">Entire Work</a></li>') + '</ul>'
    return "<html><body><div id='main'>" + nav + META + '<div id="chapters">' + chapters + "</div></div></body></html>"
NAVPAGE = ('<html><body><ol class="chapter index group">'
           '<li><a href="/works/123/chapters/11">1. One</a> <span class="datetime">(2020-01-01)</span></li>'
           '<li><a href="/works/123/chapters/12">2. Two</a> <span class="datetime">(2020-01-02)</span></li></ol></body></html>')
