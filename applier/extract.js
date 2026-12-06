// Runs inside the application page. Finds every fillable field, works out its question text,
// tags the element with data-ap="<id>" so Python can target it, and returns a description list.
() => {
  const clean = (t) => (t || "").replace(/\s+/g, " ").replace(/ /g, " ").trim();
  const visible = (el) => {
    if (!el) return false;
    const s = getComputedStyle(el);
    if (s.display === "none" || s.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  };
  const textOf = (el) => clean(el ? el.innerText || el.textContent : "");

  function nearestLabel(el, stopAt) {
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && textOf(l)) return textOf(l);
    }
    const lb = el.getAttribute("aria-labelledby");
    if (lb) {
      const t = lb.split(/\s+/).map((id) => textOf(document.getElementById(id))).join(" ");
      if (clean(t)) return clean(t);
    }
    if (el.getAttribute("aria-label")) return clean(el.getAttribute("aria-label"));
    const wrap = el.closest("label");
    if (wrap && textOf(wrap)) return textOf(wrap);
    // walk up: first ancestor holding a label-ish element that is not the field itself
    let n = el.parentElement;
    for (let i = 0; i < 6 && n && n !== stopAt; i++, n = n.parentElement) {
      const cands = n.querySelectorAll("label, legend, [class*='label' i], [class*='question' i], [class*='title' i], h3, h4, p");
      for (const c of cands) {
        if (c.contains(el) || !textOf(c) || textOf(c).length > 600) continue;
        if (c.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) return textOf(c);
      }
    }
    return clean(el.getAttribute("placeholder") || el.getAttribute("name") || "");
  }

  const isRequired = (el, label) =>
    !!(el.required || el.getAttribute("aria-required") === "true" || /\*\s*$|\*\s*\(|\(required\)/i.test(label || ""));

  const fields = [];
  let next = 0;
  const tag = (el) => {
    if (!el.hasAttribute("data-ap")) el.setAttribute("data-ap", String(next++));
    return el.getAttribute("data-ap");
  };
  const seen = new Set();

  // native selects
  for (const el of document.querySelectorAll("select")) {
    if (!visible(el) && !visible(el.parentElement)) continue;
    const label = nearestLabel(el);
    const options = [...el.options].map((o) => clean(o.text)).filter((t) => t && !/^(select|choose|please select|--)/i.test(t));
    fields.push({ id: tag(el), kind: "select", label, required: isRequired(el, label), options, multiple: el.multiple, value: clean(el.selectedOptions[0]?.text || "") });
    seen.add(el);
  }

  // radio groups (by name)
  const radios = {};
  for (const el of document.querySelectorAll("input[type=radio]")) {
    const key = el.name || el.closest("[role=radiogroup], fieldset")?.id || "r" + next;
    (radios[key] = radios[key] || []).push(el);
  }
  for (const [key, group] of Object.entries(radios)) {
    const box = group[0].closest("fieldset, [role=radiogroup]") || group[0].parentElement?.parentElement?.parentElement;
    const legend = box?.querySelector("legend, [class*='label' i], [class*='question' i]");
    let label = textOf(legend);
    if (!label || group.some((r) => legend && legend.contains(r))) label = nearestLabel(box || group[0]);
    const gid = tag(group[0]);
    group.forEach((r, i) => { r.setAttribute("data-ap-group", gid); r.setAttribute("data-ap-opt", String(i)); seen.add(r); });
    const options = group.map((r) => nearestLabel(r, box) || clean(r.value));
    fields.push({ id: gid, kind: "radio", label, required: isRequired(group[0], label), options, value: group.find((r) => r.checked) ? options[group.findIndex((r) => r.checked)] : "" });
  }

  // checkboxes: groups with a shared name become multi-choice, lone ones are consent/yes-no
  const boxes = {};
  for (const el of document.querySelectorAll("input[type=checkbox]")) {
    if (!visible(el) && !visible(el.parentElement)) continue;
    const key = el.name && el.name.length ? el.name : "c" + tag(el);
    (boxes[key] = boxes[key] || []).push(el);
  }
  for (const group of Object.values(boxes)) {
    group.forEach((b) => seen.add(b));
    if (group.length === 1) {
      const el = group[0];
      const label = nearestLabel(el);
      fields.push({ id: tag(el), kind: "checkbox", label, required: isRequired(el, label), options: [], value: el.checked ? "checked" : "" });
    } else {
      const box = group[0].closest("fieldset, [role=group]") || group[0].parentElement?.parentElement?.parentElement;
      const gid = tag(group[0]);
      group.forEach((b, i) => { b.setAttribute("data-ap-group", gid); b.setAttribute("data-ap-opt", String(i)); });
      const label = textOf(box?.querySelector("legend, [class*='label' i]")) || nearestLabel(box || group[0]);
      fields.push({ id: gid, kind: "checkbox_group", label, required: isRequired(group[0], label), options: group.map((b) => nearestLabel(b, box)), value: "" });
    }
  }

  // file inputs (often hidden behind a styled button, so no visibility check)
  for (const el of document.querySelectorAll("input[type=file]")) {
    let label = nearestLabel(el);
    if (!/resume|cv\b|cover|letter|transcript|portfolio|document/i.test(label)) {
      // styled upload widgets: climb until an ancestor's text says what the file is
      let n = el.parentElement;
      for (let i = 0; i < 7 && n; i++, n = n.parentElement) {
        const t = textOf(n);
        const m = t.match(/(resume\s*\/?\s*cv|resume|curriculum vitae|\bcv\b|cover letter|transcript|portfolio)/i);
        if (m) { label = t.length <= 120 ? t : m[0]; break; }
      }
    }
    fields.push({ id: tag(el), kind: "file", label, required: isRequired(el, label), options: [], accept: el.accept || "", value: el.files?.length ? "file" : "" });
    seen.add(el);
  }

  // text-like inputs, textareas and comboboxes
  const textSel = "input:not([type]), input[type=text], input[type=email], input[type=tel], input[type=url], input[type=number], input[type=date], input[type=search], textarea, [contenteditable=true]";
  for (const el of document.querySelectorAll(textSel)) {
    if (seen.has(el) || !visible(el) || el.disabled) continue;
    if (el.readOnly && el.getAttribute("role") !== "combobox") continue;
    if (el.closest("[aria-hidden=true]")) continue;
    const label = nearestLabel(el);
    const combo = el.getAttribute("role") === "combobox" || el.hasAttribute("aria-autocomplete") || /select__input|react-select/i.test(el.className + " " + (el.id || ""));
    const kind = combo ? "combobox" : el.tagName === "TEXTAREA" || el.isContentEditable ? "textarea" : "text";
    let value = clean(el.value || (el.isContentEditable ? el.innerText : "") || "");
    if (combo) {
      // react-select & co. clear the input after a pick and show the choice in a sibling element
      let ctl = el.closest("[class*='control' i]");
      if (!ctl) { ctl = el.parentElement; while (ctl && /input/i.test(ctl.className || "")) ctl = ctl.parentElement; ctl = ctl?.parentElement || ctl; }
      const shown = ctl ? [...ctl.querySelectorAll("[class*='single-value' i], [class*='singleValue'], [class*='multi-value__label' i]")].map(textOf).filter(Boolean) : [];
      if (shown.length) value = shown.join(", ");
    }
    fields.push({ id: tag(el), kind, label, required: isRequired(el, label), options: [], inputType: el.type || "", value });
  }

  // yes/no style button groups (Ashby and similar): 2-5 sibling buttons inside one question block
  const groups = new Map();
  for (const b of document.querySelectorAll("button, [role=button]")) {
    if (!visible(b) || b.type === "submit") continue;
    const t = textOf(b);
    if (!t || t.length > 40) continue;
    const parent = b.parentElement;
    if (!parent) continue;
    const sibs = [...parent.children].filter((c) => c.matches("button, [role=button]"));
    if (sibs.length < 2 || sibs.length > 5) continue;
    if (!sibs.some((s) => /^(yes|no)$/i.test(textOf(s)))) continue;
    groups.set(parent, sibs);
  }
  for (const [parent, sibs] of groups) {
    const gid = tag(sibs[0]);
    sibs.forEach((s, i) => { s.setAttribute("data-ap-group", gid); s.setAttribute("data-ap-opt", String(i)); });
    const label = nearestLabel(parent);
    const pressed = sibs.findIndex((s) => s.getAttribute("aria-pressed") === "true" || /selected|active/i.test(s.className));
    fields.push({ id: gid, kind: "buttons", label, required: /\*/.test(label), options: sibs.map(textOf), value: pressed >= 0 ? textOf(sibs[pressed]) : "" });
  }

  return fields.map((f) => ({ ...f, label: (f.label || "").slice(0, 500) }));
}
