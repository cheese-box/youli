"""从新增案例 JSONL 构建可离线筛选的目录和 CSV。"""

import csv
import json
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "app/data/consumer_cases.jsonl"
OUT = ROOT / "案例目录"

PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>有理 · 消费纠纷案例</title>
<style>
THEME
body{max-width:1060px;padding:36px var(--pad);margin:auto}header{margin-bottom:18px}
header small{color:var(--brand);font-weight:600}h1{margin:14px 0}header p{color:var(--muted)}
#filters{display:grid;gap:10px;grid-template-columns:repeat(4,minmax(0,1fr));margin-top:20px}
#filters .row{grid-column:1/-1}#q{flex:1}
#count{color:var(--muted);padding-bottom:10px;border-bottom:1px solid var(--border)}
details{border-bottom:1px solid var(--line);padding:15px 6px}
summary{display:grid;align-items:center;grid-template-columns:72px 1fr 100px 14px;gap:12px;list-style:none}
summary:after{content:"";width:8px;height:8px;transform:rotate(45deg);border:solid var(--muted);border-width:0 1px 1px 0}
details[open] summary:after{transform:rotate(225deg)}
details[open] summary{color:var(--brand);margin-bottom:18px}
header p,#count{font-size:13px}
@media(max-width:650px){
 #filters{grid-template-columns:1fr 1fr}
 #filters select{width:100%}
 summary{grid-template-columns:1fr auto 14px;gap:4px}
 summary span{grid-column:1/-1;grid-row:2}
 body{padding-top:20px}
}
em{color:var(--warn);font-style:normal;font-size:13px}
details p,dl{margin:12px 0;line-height:1.9}
</style><header><small>有理 · 离线目录</small>
<h1>消费纠纷案例</h1>
<p>投诉与媒体报道仅作线索，平台完结不代表已赔付。</p>
<div id="filters"><div class="row"><input id="q" type="search" aria-label="搜索案例" placeholder="搜索编号、商品或案情"><button id="clear">重置</button></div></div></header>
<p id="count"></p><main></main><script>
const rows=DATASET,fields={object_types:'消费对象',dispute_types:'纠纷类型',kind:'性质',source_name:'来源网站'};
const by=id=>document.getElementById(id);
const add=(parent,tag,str)=>{const n=document.createElement(tag);n.textContent=str;parent.append(n);return n};
const options={};
for(const [key,label] of Object.entries(fields)){
 const counts={}; for(const r of rows)for(const item of [r[key]].flat())counts[item]=(counts[item]||0)+1;
 const s=add(by('filters'),'select','');s.setAttribute('aria-label',label);options[key]=s;
 s.add(new Option('全部'+label,''));for(const [v,n] of Object.entries(counts))s.add(new Option(v+' ('+n+')',v));
}
function draw(){
 const main=document.querySelector('main');main.replaceChildren();
 for(const r of rows){
 if(!JSON.stringify(r).toLowerCase().includes(by('q').value.trim().toLowerCase()))continue;
 if(Object.entries(options).some(([k,s])=>s.value&&![r[k]].flat().includes(s.value)))continue;
 const d=add(main,'details','');const h=add(d,'summary','');add(h,'small',r.id);add(h,'span',r.title);add(h,'small',r.kind);
 add(d,'small',r.object_types.join(' / ')+'　·　'+r.dispute_types.join(' / '));
 add(d,'p',r.summary);add(d,'em',r.verification);
 const dl=add(d,'dl','');
 for(const [key,name] of Object.entries({problem:'争议焦点',facts:'事实经过',claim:'诉求',response:'商家回应',process:'处理过程',outcome:'结果或状态',legal_basis:'来源所引法规',published_at:'发布日期',locator:'原页定位'})){
 add(dl,'dt',name);add(dl,'dd',[r[key]].flat().join('、')||'未披露')}
 const a=add(d,'a',r.source_name+' · 打开原始页面 ↗');a.href=r.source_url;a.target='_blank';a.rel='noopener noreferrer'}
 by('count').textContent=main.childElementCount?'共 '+main.childElementCount+' 条匹配记录':'没有匹配记录，请调整检索条件或重置'}
by('filters').oninput=draw;
by('clear').onclick=()=>{by('q').value='';Object.values(options).forEach(s=>s.value='');draw()};
draw()
</script></html>"""  # noqa: E501


def main():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf8").splitlines()]
    assert len({r["id"] for r in rows}) == len(rows)
    assert len({(r["source_url"], r["locator"]) for r in rows}) == len(rows)
    assert len({r["facts"] for r in rows}) == len(rows)
    for r in rows:
        assert r["source_url"].startswith("https://") and r["process"] and r["verification"]
        assert date.fromisoformat(r["published_at"]) <= date.fromisoformat(r["checked_at"])
        assert all(r["object_types"]) and all(r["dispute_types"])
    OUT.mkdir(exist_ok=True)
    with (OUT / "消费纠纷案例.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: "、".join(v) if isinstance(v, list) else v for k, v in r.items()})
    payload = json.dumps(rows, ensure_ascii=False).replace("<", r"\u003c")
    (OUT / "消费纠纷案例.html").write_text(
        PAGE.replace("THEME", (ROOT / "app/static/theme.css").read_text(encoding="utf8")).replace(
            "DATASET", payload
        ),
        encoding="utf8",
    )
    print(len(rows), Counter(r["kind"] for r in rows))


if __name__ == "__main__":
    main()
