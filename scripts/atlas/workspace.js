"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const data = JSON.parse($("atlas-data").textContent);
  const {modules, documents: docs, links, overlaps, gaps} = data;
  let pages;
  const e = s => String(s ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const enc = encodeURIComponent;
  const prose = text => e(text.replace(/\[([^\]]+)\]\([^)]+\)/g,"$1").replace(/\*\*/g,"").replace(/`/g,""));
  const moduleUrl = id => "#module=" + enc(id);
  const docUrl = path => "#doc=" + enc(path);
  const link = (href, text, cls="") => `<a class="${cls}" href="${e(href)}">${e(text)}</a>`;
  const label = {active:"В очереди",blocked:"Блокировка",waiting:"Ожидает",unlisted:"Вне очереди",
    history:"История",conflict:"Сверить статус"};
  const status = {pending:"Запланировано",in_progress:"В работе",done:"Готово",deferred:"Отложено",
    blocked:"Блокировка",superseded:"Заменено",unknown:"Статус неизвестен"};
  const missing = {missing_brief:"Нет брифа",no_module_files:"Нет явного пути к модулю",ambiguous_brief:"Спорная связь"};
  function gapDetails(row) {
    const hints = (row.briefs || []).flatMap(b => Object.entries(b.hints).map(([file,n]) =>
      `<div><code>${e(file)}</code> · ${e(b.path)}:${e(n)}</div>`));
    if(!hints.length) return "";
    return `<details><summary>Упоминания в брифе · ${hints.length}</summary>${hints.join("")}</details>`;
  }
  function issueDetails(row) {
    if(row.brief_status) return `<div>В плане — ${e(status[row.task_status])}. В брифе — ${e(status[row.brief_status])}.</div>`;
    return (row.open_tasks || []).map(t => `<div>${e(t.task)} · ${e(status[t.status])}</div>`).join("");
  }
  const isLive = r => !["history","conflict"].includes(r.group);
  const unique = values => [...new Set(values)];
  const count = rows => unique(rows.map(r => r.anchor+"#"+r.task)).length;
  const planLink = r => link("#"+r.anchor, r.plan+" · "+r.task);
  const details = $("detail"), directory = $("directory"), search = $("lookup");
  const directoryData = modules.map(m => {
    const rows = links.filter(r => r.module===m.id);
    const documents = docs.filter(d => d.module===m.id);
    const live = rows.filter(isLive);
    const text = [m.id,m.purpose,...m.paths,...rows.map(r=>[r.plan,r.task,r.title,...r.files].join(" ")),
      ...documents.map(d=>[d.title,d.path,...d.headings.map(h=>h.title)].join(" "))].join(" ").toLowerCase();
    return {...m,rows,documents,text,live,total:count(live)};
  });
  const start = [...directoryData].sort((a,b) => b.total-a.total)[0];
  let selected = start?.id;
  function showDirectory() {
    const q = search.value.toLowerCase().trim();
    const found = directoryData.filter(m=>m.text.includes(q));
    const direct = q ? docs.filter(d => [d.path,d.title,...d.headings.map(h=>h.title)]
      .some(t=>t.toLowerCase().includes(q))).slice(0,6) : [];
    const declarations = q ? data.declarations.filter(r=>r.task.toLowerCase()===q) : [];
    directory.innerHTML = (declarations.length ? "<h4>Строки задач · "+declarations.length+"</h4>" +
      declarations.map(r=>link("#"+r.anchor, (r.archived?"Архив · ":"")+r.plan+" · "+r.task+" · "+
        (r.group==="conflict" ? "Сверить статус" : r.status ? status[r.status] : "Только текст, статус не подтверждён") +
        " · "+r.source+" · "+r.text,"hit")).join("") : "") +
      (direct.length ? '<h4>Документы</h4>' + direct.map(d=>
      link(docUrl(d.path),d.path.split("/").pop()+" · "+d.module,"hit")).join("") : "") +
      `<h4>Модули · ${found.length}</h4>` + found.map(m=>
        `<a href="${e(moduleUrl(m.id))}" aria-current="${m.id===selected}"><span>${e(m.id)}</span>
        <small title="Открытые задачи">${m.total||"·"}</small></a>`).join("") +
      (found.length ? "" : '<p class="dim">Совпадений нет</p>');
  }
  $("shortcuts").innerHTML = link("#overlap-files","Общие файлы · "+overlaps.length) +
    link("#unlinked","Без связи · "+gaps.length) + link("#issues","Сверить · "+data.issues.length) +
    (data.pytest ? link("#pytest","Запуски pytest · "+data.pytest.sessions.length) : "");
  search.addEventListener("input",showDirectory);
  search.addEventListener("keydown",ev=>{
    if(ev.key==="Enter") directory.querySelector("a")?.click();
    if(ev.key==="Escape") { search.value=""; showDirectory(); }
  });

  // Attach back-links to the original plan cards and to their individual tasks.
  for(const plan of data.plans) {
    const body = $(plan.anchor)?.nextElementSibling;
    if(!body) continue;
    const rows = links.filter(r=>r.anchor===plan.anchor);
    const chips = items => unique(items.map(r=>r.module)).map(m=>link(moduleUrl(m),m,"tag")).join("");
    const block = document.createElement("div");
    block.className = "atlas-cross";
    const unmet = gaps.filter(r=>r.anchor===plan.anchor);
    block.innerHTML = "Модули по брифам " + (chips(rows) || "· нет явных связей") +
      (unmet.length ? link("#unlinked="+enc(plan.anchor), "Без связи · "+unmet.length,"tag") : "");
    body.prepend(block);
    for(const li of body.querySelectorAll("ul.tasks li")) {
      const tid = li.querySelector("b")?.textContent;
      li.insertAdjacentHTML("beforeend", chips(rows.filter(r=>r.task===tid)));
    }
  }

  function cards(rows) {
    const groups = new Map();
    for(const r of rows) {
      const id = r.anchor+"#"+r.task;
      if(!groups.has(id)) groups.set(id,[]);
      groups.get(id).push(r);
    }
    return [...groups.values()].map(group=>{
      const r=group[0];
      return `<article class="ticket"><div class="ticket-meta">${planLink(r)}
        <span class="state ${e(r.group)}">${e(label[r.group])} · ${e(status[r.status])}</span></div>
        <h3>${prose(r.title)}</h3>
        ${r.task_goal?`<p>${prose(r.task_goal)}</p>`:""}
        ${r.goal?`<details><summary>Цель плана · фрагмент</summary><p>${prose(r.goal)}</p></details>`:
          (r.task_goal?"":'<p class="dim">Отдельную формулировку цели найти не удалось</p>')}
        ${group.map(t=>`<details><summary>Файлы · ${t.files.length} <code>${e(t.brief)}</code></summary>
        ${t.files.map(f=>`<div><code>${e(f)}</code></div>`).join("")}</details>`).join("")}</article>`;
    }).join("");
  }

  function collisions(items) {
    return items.map(o=>{
      const rows=links.filter(r=>r.module===o.module && r.files.includes(o.file) && isLive(r));
      return `<article class="ticket">${link(moduleUrl(o.module),o.module)}
        <h3><code>${e(o.file)}</code></h3>
        ${rows.map(r=>`<p>${planLink(r)} · ${e(r.title)}</p>`).join("")}</article>`;
    }).join("");
  }

  function drawModule(m, view, testId) {
    const md = m.documents;
    const conflicts = m.rows.filter(r=>r.group==="conflict");
    const past = m.rows.filter(r=>r.group==="history");
    const common = overlaps.filter(r=>r.module===m.id);
    const quick = ["README","STATUS","DECISIONS"].map(name=>md.find(d=>
      m.paths.some(prefix=>d.path===prefix+name+".md"))).filter(Boolean);
    const base=moduleUrl(m.id);
    details.innerHTML = `<div class="kicker">МОДУЛЬ</div><h2>${e(m.id)}</h2>
      <p class="purpose">${e(m.purpose)}</p><code>${m.paths.map(e).join(" · ")}</code>
      <nav class="modes">${link(base,"Задачи · "+m.total,!view?"on":"")}
      ${link(base+"&view=docs","Документация · "+md.length,view==="docs"?"on":"")}
      ${link(base+"&view=tests","Тесты · "+(data.test_counts[m.id]||0),view==="tests"?"on":"")}
      ${quick.map(d=>link(docUrl(d.path),d.path.split("/").pop().slice(0,-3))).join("")}</nav>`;
    if(view==="tests") {
      const box = document.createElement("section");
      details.append(box);
      showTests(m,box,testId).catch(()=>{box.textContent="Не удалось открыть карточки. Проверьте сборку и поддержку gzip в браузере.";});
      return;
    }
    if(view==="docs") {
      details.insertAdjacentHTML("beforeend", md.map(d=>`<article class="ticket">
        ${link(docUrl(d.path),d.title||d.path,"doc-title")}<p><code>${e(d.path)}</code></p></article>`).join("") ||
        '<p class="dim">В каталоге модуля и реестре нет доступных документов Markdown.</p>');
      return;
    }
    details.insertAdjacentHTML("beforeend",
      (common.length?`<details class="notice"><summary>Общие файлы нескольких планов · ${common.length}</summary>${collisions(common)}</details>`:"")+
      (conflicts.length?`<details class="notice"><summary>Сверить статусы · ${count(conflicts)}</summary>${cards(conflicts)}</details>`:"")+
      (cards(m.live) || '<p class="dim">В открытых брифах не найдено явных правок. Проверьте раздел «Без связи».</p>')+
      (past.length?`<details><summary>История · ${count(past)}</summary>${cards(past)}</details>`:""));
  }

  const observations = t => data.pytest?.cards[t.id]?.cases || [];
  function outcomes(cases) {
    const counts = new Map();
    for (const c of cases) counts.set(c.result,(counts.get(c.result)||0)+1);
    return [...counts].map(([key,n])=>e(key)+" × "+n).join(" · ");
  }
  function runChanges(changes) {
    const groups={sources:"Python",config:"Настройки",environment:"Окружение",config_file:"Файл конфигурации"};
    return Object.entries(changes||{}).map(([key,d])=>{
      if(key==="sha") return `<div>HEAD · <code>${e(d.before)} → ${e(d.now)}</code></div>`;
      if(d.detail) return `<div>${e(groups[key])} · ${key==="config_file"?"вне снимка":"нет детализации в отчёте"}</div>`;
      return `<div>${e(groups[key])} · всего изменений ${d.total} (до 10 на группу)`+
        [["modified","Изменены"],["added","Добавлены"],["removed","Удалены"]].map(([kind,title])=>
          d[kind]?`<div>${title} · <code>${d[kind].map(e).join(" · ")}</code></div>`:"").join("")+"</div>";
    }).join("");
  }
  function drawRuns(report) {
    if(!report) {
      details.textContent="В этой сборке нет отчётов. Передайте workspace --project ИМЯ --runs ФАЙЛ.";
      return;
    }
    const total = report.sessions.reduce((n,r)=>n+r.cases,0);
    details.innerHTML = `<div class="kicker">PYTEST · ${e(report.project)}</div><h2>Запуски на момент сборки</h2>
      <p>С карточками связано ${report.linked_cases} из ${total} случаев. Учитываются только отчёты с совпавшими входами (matched).
      Результаты отдельных запусков не доказывают покрытие или выполнение требования.</p>` +
      report.sessions.map(r=>`<div class="gap"><b>${e(r.status)}</b> · в отчёте ${r.cases} · ${e(r.started)} <code>${e(r.id)}</code>
        ${r.changed?`<div>Во время запуска изменились группы · ${r.changed.map(e).join(" · ")}</div>`:""}
        ${r.differences?"С начала запуска до сборки"+runChanges(r.differences):""}
        ${r.results ? `<div>Код выхода ${r.exitcode} · без запуска ${r.not_started} ·
        ${Object.entries(r.results).map(([key,n])=>e(key)+" × "+n).join(" · ")}</div>` : ""}</div>`).join("") +
      Object.entries(report.cards).map(([id,t])=>`<article class="ticket">
        ${link(moduleUrl(t.module)+"&view=tests&test="+enc(id),id)}
        <p>${outcomes(t.cases)}</p></article>`).join("");
  }
  let packs;
  async function showTests(m,box,testId,query="") {
    const gaps=data.test_gaps.filter(g=>g.module===m.id);
    const inDoc=box.closest("dialog");
    const destination=(url,label)=>inDoc?
      `<a href="${e(url)}" target="_blank" rel="noopener">${e(label)} · в новой вкладке ↗</a>`:link(url,label);
    box.innerHTML=`<p class="dim">Статический разбор исходников модуля. ${data.pytest ?
      destination("#pytest","Отчёты pytest на момент сборки") : "Результаты запусков pytest не подключены."}</p>
        ${gaps.length?`<details class="notice"><summary>Пробелы · ${gaps.length}</summary>${gaps.map(g=>`<p>${e(g.path)} · ${e(g.reason)}</p>`).join("")}</details>`:""}
        <div class="test-tools"><input type="search" aria-label="Поиск по тестам" placeholder="Имя, файл, данные или описание">
        <select aria-label="Файл с тестами"><option value="">Все файлы</option></select>
        ${data.pytest?'<label><input type="checkbox"> Есть фазы pytest</label>':""}</div>
        <div class="test-results">Чтение карточек…</div>`;
    packs ??= JSON.parse($("atlas-tests").textContent);
    const results=box.querySelector(".test-results"), field=box.querySelector("input"), files=box.querySelector("select");
    const observed=box.querySelector('input[type="checkbox"]');
    field.value=query;
    if(!Object.hasOwn(packs,m.id)) {
      results.textContent = "Тесты в файлах модуля не найдены. Проверьте также внешних потребителей.";
      return;
    }
    const zipped = Uint8Array.from(atob(packs[m.id]), c=>c.charCodeAt(0));
    const stream = new Blob([zipped]).stream().pipeThrough(new DecompressionStream("gzip"));
    const tests = await new Response(stream).json();
    if(!box.isConnected) return;
    const paths = unique(tests.map(t=>t.path));
    for (const p of paths) {
      const name=p.split("/").pop();
      const duplicate=paths.some(other=>other!==p && other.split("/").pop()===name);
      files.add(new Option(duplicate?p:name,p));
    }
    const base=moduleUrl(m.id)+"&view=tests";
    let page=0, focus=testId;
    const snippets=(items,fallback)=>items.length?items.map(s=>`<code>${e(s)}</code>`).join(""):`<small>${fallback}</small>`;
    function card(t) {
      const cases=observations(t);
      const runs=cases.length ? `<details class="expect"><summary>pytest · ${outcomes(cases)}</summary>
        ${cases.map(c=>`<div><code>${e(c.nodeid)}</code><b>${e(c.result)}</b> · ${e(c.run)}</div>`).join("")}</details>` :
        data.pytest ? '<p class="dim">Совпавших запусков для этого определения нет.</p>' : "";
      const facts=(t.facts||[]).map(f=>
        `<div class="assertion">${f.condition?`<b>${e(f.condition)}</b>`:""}<code>${e(f.actual||"Действие")}</code><span>${f.operator==="raises"?"вызывает исключение":e(f.operator)}</span><code>${e(f.expected)}</code></div>`).join("");
      const title=t.name.split(".").pop().replace(/^test_/,"").replaceAll("_"," ");
      const description=t.description?`<p class="why">${e(t.description)}</p>`:
        t.comment?`<p class="why">Комментарий автора · ${e(t.comment)}</p>`:
        '<p class="dim">Описание в тесте отсутствует. Заголовок получен из имени функции.</p>';
      return `<article class="ticket test">
        ${destination(base+"&test="+enc(t.id), t.path+":"+t.line)}<h3>${e(title)}</h3>${description}
        ${t.shared?'<p class="dim">Общее определение. Конкретный класс указан в результатах pytest.</p>':""}${runs}
        ${t.marks?`<div class="notice">Метки запуска · условия не вычислялись${t.marks.map(x=>`<div>${e(x)}</div>`).join("")}</div>`:""}
        <div class="test-grid"><div><h4>Вход и подготовка</h4>${snippets(t.inputs,"Явная подготовка не найдена")}</div>
        <div><h4>Вызовы</h4>${snippets(t.actions,"Отдельный вызов не найден")}</div></div>
        <div class="expect"><h4>Что ожидается</h4>${facts}
        ${facts?`<details><summary>Выражения проверок · фрагмент</summary>${snippets(t.expected,"")}</details>`:
           snippets(t.expected,"Явная проверка не найдена. Посмотрите исходник и вспомогательные функции.")}</div>
        <details class="source"><summary>Исходный код · ${e(t.name)}</summary><pre><code>${e(t.code)}</code></pre></details>
        </article>`;
    }
    function draw() {
      const q=field.value.trim().toLowerCase();
      const matches=tests.filter(t=>(!focus||t.id===focus)&&(!files.value||t.path===files.value)&&
        (!q||[t.id,t.description,t.comment,...(t.marks||[]),...t.inputs,...t.actions,...t.expected,
          t.code,...observations(t).map(c=>c.nodeid)].join(" ").toLowerCase().includes(q)));
      const rows=observed?.checked?matches.filter(t=>observations(t).length):matches;
      const start=page*10, hidden=matches.length-rows.length;
      results.innerHTML=`<div class="pager">${focus?link(base,"← Все тесты"):""}
        <span>${rows.length?`${start+1}–${Math.min(start+10,rows.length)} из ${rows.length}`:"Ничего не найдено"}
        ${hidden?` · скрыто без наблюдений ${hidden}`:""}</span>
        <button data-step="-1" ${page===0?"disabled":""}>Назад</button>
        <button data-step="1" ${start+10>=rows.length?"disabled":""}>Далее</button></div>`+
        rows.slice(start,start+10).map(card).join("");
    }
    results.addEventListener("click",ev=>{
      if(ev.target.dataset.step){page+=Number(ev.target.dataset.step);draw();}
    });
    const filter=()=>{
      if(focus) history.replaceState(null,"",base);
      page=0;focus=null;draw();
    };
    if(observed) observed.onchange=()=>{page=0;draw();};
    field.oninput=filter;files.onchange=filter;draw();
  }

  function drawDoc(doc, section) {
    if(!pages) pages = JSON.parse($("atlas-docs").textContent);
    const parent = moduleUrl(doc.module);
    const count=data.test_counts[doc.module]||0;
    details.innerHTML = `<nav class="modes">${link(parent,"← "+doc.module)}
      ${link(parent+"&view=docs","Все документы модуля")}</nav><code>${e(doc.path)}</code>
      ${count?`<div class="doc-tests pager"><button type="button" id="find-tests">Найти в тестах · ${count}</button>
        <span>Выделите фрагмент текста или введите запрос после открытия</span></div>
        <dialog id="test-panel" aria-labelledby="test-heading">
          <div class="pager"><span id="test-heading">Тесты · ${e(doc.module)}</span>
          <button type="button" autofocus>Вернуться к тексту</button></div><section></section>
        </dialog>`:""}
      <div class="reading"><article id="manual"></article><nav id="outline"><h4>Разделы</h4>
      ${doc.headings.filter(h=>h.level<=3).map(h=>
        link(docUrl(doc.path)+"&section="+enc(h.id),h.title,"level"+h.level)).join("")}</nav></div>`;
    $("manual").innerHTML = pages[doc.path];
    if(count) {
      const panel=$("test-panel"), open=$("find-tests");
      panel.querySelector("button").onclick=()=>panel.close();
      open.onclick=()=>{
        const selection=window.getSelection();
        const query=selection?.rangeCount && $("manual").contains(selection.getRangeAt(0).commonAncestorContainer)
          ? selection.toString().trim() : "";
        const box=document.createElement("section");
        panel.querySelector("section").replaceWith(box);
        panel.showModal();
        panel.scrollTop=0;
        showTests({id:doc.module},box,null,query).catch(()=>{box.textContent="Не удалось открыть карточки.";});
      };
    }
    const target = section && $("md-"+section);
    if(target) target.scrollIntoView();
    if(section && !target) $("manual").insertAdjacentHTML("afterbegin",'<p class="notice">Раздел по ссылке не найден.</p>');
  }

  function route() {
    const hash=location.hash.slice(1), url = new URLSearchParams(hash);
    document.querySelector("details.switcher").open=false;
    if(hash.startsWith("plan-")) {
      let anchor=hash;
      try { anchor=decodeURIComponent(hash); } catch { return; }
      const card = $(anchor)?.closest("details.plan") || $(hash)?.closest("details.plan");
      if(card) {
        card.open=true;
        const parent = card.parentElement.closest("details");
        if(parent) parent.open=true;
        card.querySelector("details.tasklist")?.setAttribute("open","");
        window.scrollTo(0,0);
      }
      return;
    }
    if(!hash && !$("tab-atlas").checked) return;
    $("tab-atlas").checked=true;
    const doc=docs.find(d=>d.path===url.get("doc"));
    selected=doc?.module ?? url.get("module") ?? selected;
    const m=directoryData.find(r=>r.id===selected);
    window.scrollTo(0,0);
    if(hash==="pytest") {
      drawRuns(data.pytest);
    } else if(hash==="overlap-files") {
      details.innerHTML = '<h2>Общие файлы</h2><p class="purpose">Сверьте задачи разных планов перед новой правкой. Общий путь сам по себе не доказывает дублирование.</p>' +
        (collisions(overlaps) || '<p>Пересечений по явным путям нет.</p>');
    } else if(url.has("issues")) {
      details.innerHTML = `<h2>Сверить · ${data.issues.length}</h2><p>Проверены статусы планов, повторные идентификаторы тестов и явные ссылки на строки Python. Содержание текста и выполнение тестов требуют отдельной проверки.</p>` +
        data.issues.map(r=>`<div class="gap"><b>${e(r.code)}</b> ${e(r.source)} ${e(r.task)} ${e(r.target)}${issueDetails(r)}</div>`).join("");
    } else if(url.has("unlinked")) {
      const rows=gaps.filter(r=>!url.get("unlinked")||r.anchor===url.get("unlinked"));
      details.innerHTML = `<h2>Без связи · ${rows.length}</h2><p class="purpose">Задачи без подтверждённой привязки к модулю. Здесь могут быть и задачи без правок кода.</p>` +
        rows.map(r=>`<div class="gap">${planLink(r)} <small>${e(label[r.group])} · ${e(missing[r.reason])}</small><div>${e(r.title)}</div>${gapDetails(r)}</div>`).join("");
    } else if(doc) drawDoc(doc,url.get("section"));
    else if(m && !url.has("doc")) drawModule(m,url.get("view"),url.get("test"));
    else details.innerHTML = "<p>Адрес не найден в этой сборке.</p>";
    showDirectory();
    if(!search.value) {
      const active=directory.querySelector('[aria-current=true]');
      if(active) directory.scrollTop = active.offsetTop-directory.offsetTop-100;
    }
  }
  document.querySelector("nav.tabs").addEventListener("change",()=>{
    if(location.hash) history.replaceState(null,"",location.href.split("#")[0]);
    if($("tab-atlas").checked) route();
    window.scrollTo(0,0);
  });
  document.querySelector("a.back").addEventListener("click",()=>{$("tab-queue").checked=true;});
  const meta = document.createElement("div");
  meta.className="meta";
  meta.textContent = "Снимок "+data.snapshot.built_at+" · "+data.snapshot.branch+" · "+data.snapshot.head.slice(0,12)+" · изменений "+data.snapshot.local_changes+" · проверить через atlas doctor";
  document.querySelector(".topbar").append(meta);
  window.addEventListener("hashchange",route);
  route();
})();
