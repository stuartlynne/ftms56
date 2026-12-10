"""Build public Markdown pages only; never copy the working tree or configuration."""
from pathlib import Path
import html
import re
import posixpath
from urllib.parse import urlsplit
import shutil
import markdown2

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / '_site'
if OUT.exists():
    shutil.rmtree(OUT)
OUT.mkdir()
files = [ROOT/'README.md', ROOT/'README-Details.md', ROOT/'ftms-graphic1.md']
files += sorted((ROOT/'docs').rglob('*.md'))
files += sorted(ROOT.glob('ftms56-remote-*.md'))
if (ROOT/'sensors-graphic1.md').exists():
    files.append(ROOT/'sensors-graphic1.md')
for src in files:
    rel = src.relative_to(ROOT)
    target = Path('index.html') if rel == Path('README.md') else rel.with_suffix('.html')
    prefix = '../' * (len(target.parts)-1)
    content = re.sub(r'^```mermaid\n(.*?)^```[ \t]*$', lambda m: '<pre class="mermaid">'+html.escape(m[1])+'</pre>', src.read_text(), flags=re.M|re.S)
    body = str(markdown2.markdown(content, extras=['fenced-code-blocks', 'tables', 'header-ids']))
    body = re.sub(r'<pre><code class="(?:language-)?mermaid">(.*?)</code></pre>', r'<pre class="mermaid">\1</pre>', body, flags=re.S)
    def link(m):
        url = m[1]
        if '://' in url or url.startswith(('mailto:', '#')):
            return m[0]
        if url.endswith('README.md#install'):
            url = url[:-len('README.md#install')] + 'README-Details.md#install'
        parsed = urlsplit(url)
        source_path = posixpath.normpath(str(rel.parent / parsed.path))
        if parsed.path and not any(source_path == str(f.relative_to(ROOT)) for f in files) and not source_path.startswith('docs/images/'):
            return 'href="https://github.com/stuartlynne/ftms56/blob/develop/'+urlsplit(source_path).path+('\x23'+parsed.fragment if parsed.fragment else '')+'"'
        url = re.sub(r'(?<![\w-])README\.md(?=#|$)', 'index.html', url)
        url = re.sub(r'\.md(?=#|$)', '.html', url)
        return 'href="'+url+'"'
    body = re.sub(r'href="([^"]+)"', link, body)
    title = re.search(r'^# (.+)$', src.read_text(), re.M)
    title = html.escape(title[1] if title else src.stem)
    page = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><meta name="description" content="FTMS56 connects training sensors, local applications and remote coaches.">
<link rel="stylesheet" href="{prefix}site.css"></head><body>
<header><a class="brand" href="{prefix}index.html"><span>56</span> ftms56</a><nav aria-label="Main navigation"><a href="{prefix}README-Details.html#install">Install</a><a href="{prefix}docs/coach-app.html">For coaches</a><a href="https://github.com/stuartlynne/ftms56">GitHub</a></nav></header>
<main>{body}</main><footer>ftms56 · A sensor hub for your training equipment · <a href="https://github.com/stuartlynne/ftms56">Source and feedback</a></footer>
<script type="module">import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11.12.0/dist/mermaid.esm.min.mjs';mermaid.initialize({{startOnLoad:true,securityLevel:'strict',theme:'base',themeVariables:{{primaryColor:'#fffef9',primaryTextColor:'#193739',primaryBorderColor:'#126c58',lineColor:'#126c58',secondaryColor:'#e5eee1',tertiaryColor:'#edf2ed',fontFamily:'system-ui'}}}});</script>
</body></html>'''
    dst = OUT/target
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(page)
shutil.copytree(ROOT/'docs/images', OUT/'docs/images')
shutil.copy(ROOT/'pages/site.css', OUT/'site.css')
(OUT/'CNAME').write_text('ftms.wimsey.dev\n')
(OUT/'.nojekyll').touch()
print(f'Built {len(files)} public pages in {OUT}')
