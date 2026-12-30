/* Offline zero-dependency LaTeX -> native MathML renderer for Muse Glimmer 1.5 (CSP-safe). */
(() => {
  const GREEK = {
    alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ϵ", varepsilon: "ε",
    zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ",
    lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", varpi: "ϖ", rho: "ρ",
    varrho: "ϱ", sigma: "σ", varsigma: "ς", tau: "τ", upsilon: "υ",
    phi: "ϕ", varphi: "φ", chi: "χ", psi: "ψ", omega: "ω",
    Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π",
    Sigma: "Σ", Upsilon: "Υ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  };

  const SYMBOLS = {
    cdot: "⋅", times: "×", div: "÷", pm: "±", mp: "∓", ast: "∗", star: "⋆", circ: "∘",
    bullet: "∙", oplus: "⊕", otimes: "⊗", approx: "≈", equiv: "≡", neq: "≠", ne: "≠",
    leq: "≤", le: "≤", geq: "≥", ge: "≥", ll: "≪", gg: "≫", propto: "∝", sim: "∼",
    simeq: "≃", cong: "≅", doteq: "≐", in: "∈", notin: "∉", ni: "∋", subset: "⊂",
    subseteq: "⊆", supset: "⊃", supseteq: "⊇", cup: "∪", cap: "∩", setminus: "∖",
    emptyset: "∅", varnothing: "∅", forall: "∀", exists: "∃", nexists: "∄",
    infty: "∞", partial: "∂", nabla: "∇", angle: "∠", perp: "⊥", parallel: "∥",
    to: "→", rightarrow: "→", longrightarrow: "⟶", leftarrow: "←", longleftarrow: "⟵",
    leftrightarrow: "↔", Rightarrow: "⇒", Longrightarrow: "⟹", Leftarrow: "⇐",
    Leftrightarrow: "⇔", iff: "⟺", implies: "⟹", mapsto: "↦", uparrow: "↑", downarrow: "↓",
    dots: "…", ldots: "…", cdots: "⋯", vdots: "⋮", ddots: "⋱", prime: "′",
    hbar: "ℏ", ell: "ℓ", Re: "ℜ", Im: "ℑ", aleph: "ℵ", wp: "℘",
    deg: "°", langle: "⟨", rangle: "⟩", lceil: "⌈", rceil: "⌉", lfloor: "⌊", rfloor: "⌋",
    quad: "\u2003", qquad: "\u2003\u2003", " ": "\u00a0", ",": "\u2009", ";": "\u2004",
    ":": "\u2005", "!": "", "%": "%", "$": "$", "#": "#", "&": "&", "_": "_",
    "{": "{", "}": "}", "|": "‖", backslash: "\\", neg: "¬", land: "∧", lor: "∨",
  };

  const BIG_OPS = {
    sum: "∑", prod: "∏", coprod: "∐", int: "∫", iint: "∬", iiint: "∭", oint: "∮",
    bigcup: "⋃", bigcap: "⋂", bigoplus: "⨁", bigotimes: "⨂",
  };

  const FUNCS = new Set([
    "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh", "coth", "log", "ln", "lg", "exp", "det", "dim",
    "deg", "ker", "rank", "tr", "mod", "bmod", "gcd", "lcm", "sup", "inf",
    "lim", "limsup", "liminf", "min", "max", "arg", "Pr", "sgn", "atan2", "Re", "Im",
  ]);

  const UNDER_OVER_FUNCS = new Set(["lim", "limsup", "liminf", "min", "max", "sup", "inf", "arg"]);

  const ACCENTS = {
    hat: "^", widehat: "^", tilde: "~", widetilde: "~", bar: "¯", overline: "¯",
    vec: "→", dot: "˙", ddot: "¨", check: "ˇ", breve: "˘", acute: "´", grave: "`",
  };

  const BLACKBOARD = {
    R: "ℝ", N: "ℕ", Z: "ℤ", Q: "ℚ", C: "ℂ", E: "𝔼", P: "ℙ", I: "𝕀", F: "𝔽",
  };

  const ENV_DELIMS = {
    pmatrix: ["(", ")"],
    bmatrix: ["[", "]"],
    Bmatrix: ["{", "}"],
    vmatrix: ["|", "|"],
    Vmatrix: ["‖", "‖"],
    matrix: ["", ""],
    cases: ["{", ""],
  };

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isLetter(ch) {
    return (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z");
  }

  function isDigit(ch) {
    return ch >= "0" && ch <= "9";
  }

  class Parser {
    constructor(src) {
      this.src = src;
      this.pos = 0;
      this.len = src.length;
    }

    skipWs() {
      while (this.pos < this.len && /\s/.test(this.src[this.pos])) this.pos++;
    }

    peek() {
      return this.pos < this.len ? this.src[this.pos] : "";
    }

    readCommand() {
      // assumes current char is '\'
      this.pos++;
      if (this.pos >= this.len) return "";
      const ch = this.src[this.pos];
      if (!isLetter(ch)) {
        this.pos++;
        return ch;
      }
      const start = this.pos;
      while (this.pos < this.len && isLetter(this.src[this.pos])) this.pos++;
      return this.src.slice(start, this.pos);
    }

    readRawGroup() {
      this.skipWs();
      if (this.peek() !== "{") {
        if (this.peek() === "\\") return "\\" + this.readCommand();
        return this.src[this.pos++] || "";
      }
      this.pos++; // skip '{'
      let depth = 1;
      const start = this.pos;
      while (this.pos < this.len && depth > 0) {
        const c = this.src[this.pos];
        if (c === "\\") {
          this.pos += 2;
          continue;
        }
        if (c === "{") depth++;
        else if (c === "}") depth--;
        if (depth > 0) this.pos++;
      }
      const out = this.src.slice(start, this.pos);
      if (this.peek() === "}") this.pos++;
      return out;
    }

    readOptionalBracket() {
      this.skipWs();
      if (this.peek() !== "[") return null;
      this.pos++;
      const start = this.pos;
      let depth = 1;
      while (this.pos < this.len && depth > 0) {
        const c = this.src[this.pos];
        if (c === "[") depth++;
        else if (c === "]") depth--;
        if (depth > 0) this.pos++;
      }
      const out = this.src.slice(start, this.pos);
      if (this.peek() === "]") this.pos++;
      return out;
    }

    readDelim() {
      this.skipWs();
      if (this.peek() === "\\") {
        const cmd = this.readCommand();
        if (cmd === ".") return "";
        if (cmd === "{" || cmd === "}") return cmd;
        if (cmd === "|") return "‖";
        if (SYMBOLS[cmd]) return SYMBOLS[cmd];
        return cmd;
      }
      const c = this.src[this.pos++] || "";
      return c === "." ? "" : c;
    }

    parseSeq(stopTokens = null, displayMode = false) {
      const items = [];
      while (this.pos < this.len) {
        this.skipWs();
        if (this.pos >= this.len) break;
        const ch = this.peek();
        if (ch === "}") break;
        if (stopTokens && stopTokens.some((t) => this.src.startsWith(t, this.pos))) break;

        let atom = this.parseAtom(displayMode);
        if (atom === null) continue;

        // Attach subscripts and superscripts in any order
        let sub = null;
        let sup = null;
        while (true) {
          this.skipWs();
          const p = this.peek();
          if (p === "_" && sub === null) {
            this.pos++;
            sub = this.parseArg(false);
          } else if (p === "^" && sup === null) {
            this.pos++;
            sup = this.parseArg(false);
          } else {
            break;
          }
        }

        if (sub !== null || sup !== null) {
          const useUnderOver = atom.bigOp && displayMode;
          if (sub !== null && sup !== null) {
            atom = {
              ml: useUnderOver
                ? `<munderover>${atom.ml}${sub}${sup}</munderover>`
                : `<msubsup>${atom.ml}${sub}${sup}</msubsup>`,
            };
          } else if (sub !== null) {
            atom = {
              ml: useUnderOver
                ? `<munder>${atom.ml}${sub}</munder>`
                : `<msub>${atom.ml}${sub}</msub>`,
            };
          } else {
            atom = {
              ml: useUnderOver
                ? `<mover>${atom.ml}${sup}</mover>`
                : `<msup>${atom.ml}${sup}</msup>`,
            };
          }
        }
        items.push(atom.ml);
      }
      if (items.length === 0) return "<mrow></mrow>";
      if (items.length === 1) return items[0];
      return `<mrow>${items.join("")}</mrow>`;
    }

    parseArg(displayMode = false) {
      this.skipWs();
      if (this.peek() === "{") {
        this.pos++;
        const inner = this.parseSeq(null, displayMode);
        if (this.peek() === "}") this.pos++;
        return inner;
      }
      const a = this.parseAtom(displayMode);
      return a ? a.ml : "<mrow></mrow>";
    }

    parseEnvironment(envName) {
      const endTag = `\\end{${envName}}`;
      const endIdx = this.src.indexOf(endTag, this.pos);
      let body;
      if (endIdx === -1) {
        body = this.src.slice(this.pos);
        this.pos = this.len;
      } else {
        body = this.src.slice(this.pos, endIdx);
        this.pos = endIdx + endTag.length;
      }

      // Split rows on \\ (outside nested braces/envs)
      const rows = [];
      let cur = "";
      let depth = 0;
      for (let i = 0; i < body.length; i++) {
        const c = body[i];
        if (c === "{") depth++;
        else if (c === "}") depth = Math.max(0, depth - 1);
        if (depth === 0 && c === "\\" && body[i + 1] === "\\") {
          rows.push(cur);
          cur = "";
          i++;
          // skip optional row spacing like [4pt]
          if (body[i + 1] === "[") {
            const close = body.indexOf("]", i + 1);
            if (close !== -1) i = close;
          }
          continue;
        }
        cur += c;
      }
      if (cur.trim()) rows.push(cur);

      const isAligned = /^(aligned|align\*?|eqnarray\*?|gather\*?)$/.test(envName);
      const renderedRows = rows.map((row) => {
        const cells = [];
        let cell = "";
        let d = 0;
        for (let i = 0; i < row.length; i++) {
          const c = row[i];
          if (c === "{") d++;
          else if (c === "}") d = Math.max(0, d - 1);
          if (d === 0 && c === "&" && row[i - 1] !== "\\") {
            cells.push(cell.trim());
            cell = "";
            continue;
          }
          cell += c;
        }
        cells.push(cell.trim());
        const tds = cells.map((ct, idx) => {
          const align = isAligned ? (idx === 0 ? ' columnalign="right"' : ' columnalign="left"') : "";
          return `<mtd${align}>${latexToMathMLInner(ct, true)}</mtd>`;
        });
        return `<mtr>${tds.join("")}</mtr>`;
      });

      const table = `<mtable>${renderedRows.join("")}</mtable>`;
      const delims = ENV_DELIMS[envName];
      if (delims) {
        const [l, r] = delims;
        return `<mrow>${l ? `<mo>${esc(l)}</mo>` : ""}${table}${r ? `<mo>${esc(r)}</mo>` : ""}</mrow>`;
      }
      return table;
    }

    parseAtom(displayMode = false) {
      this.skipWs();
      if (this.pos >= this.len) return null;
      const ch = this.peek();

      if (ch === "{") {
        this.pos++;
        const inner = this.parseSeq(null, displayMode);
        if (this.peek() === "}") this.pos++;
        return { ml: inner };
      }

      if (ch === "\\") {
        const cmd = this.readCommand();
        if (cmd === "frac" || cmd === "dfrac" || cmd === "tfrac" || cmd === "cfrac") {
          const num = this.parseArg(cmd === "dfrac" || displayMode);
          const den = this.parseArg(cmd === "dfrac" || displayMode);
          return { ml: `<mfrac>${num}${den}</mfrac>` };
        }
        if (cmd === "binom" || cmd === "dbinom" || cmd === "tbinom") {
          const n = this.parseArg(false);
          const k = this.parseArg(false);
          return { ml: `<mrow><mo>(</mo><mfrac linethickness="0">${n}${k}</mfrac><mo>)</mo></mrow>` };
        }
        if (cmd === "sqrt") {
          const opt = this.readOptionalBracket();
          const rad = this.parseArg(false);
          if (opt !== null) {
            return { ml: `<mroot>${rad}${latexToMathMLInner(opt, false)}</mroot>` };
          }
          return { ml: `<msqrt>${rad}</msqrt>` };
        }
        if (cmd === "left") {
          const l = this.readDelim();
          const inner = this.parseSeq(["\\right"], displayMode);
          let r = "";
          if (this.src.startsWith("\\right", this.pos)) {
            this.pos += 6;
            r = this.readDelim();
          }
          return {
            ml: `<mrow>${l ? `<mo stretchy="true">${esc(l)}</mo>` : ""}${inner}${r ? `<mo stretchy="true">${esc(r)}</mo>` : ""}</mrow>`,
          };
        }
        if (cmd === "right") {
          // unmatched \right, consume delim gracefully
          const r = this.readDelim();
          return { ml: r ? `<mo>${esc(r)}</mo>` : "" };
        }
        if (cmd === "begin") {
          const envName = this.readRawGroup().trim();
          return { ml: this.parseEnvironment(envName) };
        }
        if (cmd === "text" || cmd === "textrm" || cmd === "mbox" || cmd === "textup") {
          const t = this.readRawGroup();
          return { ml: `<mtext>${esc(t)}</mtext>` };
        }
        if (cmd === "mathrm" || cmd === "operatorname") {
          const t = this.readRawGroup();
          return { ml: `<mi mathvariant="normal">${esc(t)}</mi>` };
        }
        if (cmd === "mathbf" || cmd === "boldsymbol" || cmd === "bm") {
          const inner = this.parseArg(false);
          return { ml: `<mstyle mathvariant="bold">${inner}</mstyle>` };
        }
        if (cmd === "mathit") {
          const inner = this.parseArg(false);
          return { ml: `<mstyle mathvariant="italic">${inner}</mstyle>` };
        }
        if (cmd === "mathbb") {
          const t = this.readRawGroup().trim();
          const mapped = [...t].map((c) => BLACKBOARD[c] || c).join("");
          return { ml: `<mi mathvariant="normal">${esc(mapped)}</mi>` };
        }
        if (cmd === "mathcal") {
          const t = this.readRawGroup().trim();
          return { ml: `<mi mathvariant="script">${esc(t)}</mi>` };
        }
        if (ACCENTS[cmd]) {
          const base = this.parseArg(false);
          const acc = ACCENTS[cmd];
          return { ml: `<mover accent="true">${base}<mo>${esc(acc)}</mo></mover>` };
        }
        if (cmd === "underline") {
          const base = this.parseArg(false);
          return { ml: `<munder accentunder="true">${base}<mo>_</mo></munder>` };
        }
        if (cmd === "boxed") {
          const base = this.parseArg(displayMode);
          return { ml: `<menclose notation="box">${base}</menclose>` };
        }
        if (cmd === "cancel") {
          const base = this.parseArg(false);
          return { ml: `<menclose notation="updiagonalstrike">${base}</menclose>` };
        }
        if (cmd === "displaystyle" || cmd === "textstyle" || cmd === "scriptstyle" || cmd === "limits" || cmd === "nolimits" || cmd === "big" || cmd === "Big" || cmd === "bigg" || cmd === "Bigg") {
          return null;
        }
        if (cmd === "phantom" || cmd === "hphantom") {
          this.readRawGroup();
          return { ml: `<mspace width="0.6em"/>` };
        }
        if (cmd === "mspace") {
          this.readRawGroup();
          return { ml: `<mspace width="0.4em"/>` };
        }
        if (cmd === "color" || cmd === "textcolor") {
          const col = this.readRawGroup().trim();
          const safeCol = /^[#a-zA-Z0-9(),.\s%-]+$/.test(col) ? col : "inherit";
          if (cmd === "textcolor") {
            const inner = this.parseArg(false);
            return { ml: `<mstyle mathcolor="${esc(safeCol)}">${inner}</mstyle>` };
          }
          return null;
        }
        if (cmd === "pmod") {
          const inner = this.parseArg(false);
          return { ml: `<mrow><mo>(</mo><mo>mod</mo><mspace width="0.25em"/>${inner}<mo>)</mo></mrow>` };
        }
        if (cmd === "not") {
          const next = this.peek() === "\\" ? this.readCommand() : this.src[this.pos++];
          if (next === "=") return { ml: "<mo>≠</mo>" };
          if (next === "in") return { ml: "<mo>∉</mo>" };
          if (next === "subset") return { ml: "<mo>⊄</mo>" };
          return { ml: `<mo>¬</mo>` };
        }
        if (BIG_OPS[cmd]) {
          return { ml: `<mo largeop="true">${BIG_OPS[cmd]}</mo>`, bigOp: true };
        }
        if (GREEK[cmd]) {
          const isUpper = cmd[0] >= "A" && cmd[0] <= "Z";
          return { ml: `<mi${isUpper ? ' mathvariant="normal"' : ""}>${GREEK[cmd]}</mi>` };
        }
        if (FUNCS.has(cmd)) {
          return { ml: `<mi mathvariant="normal">${esc(cmd)}</mi>`, bigOp: UNDER_OVER_FUNCS.has(cmd) };
        }
        if (cmd in SYMBOLS) {
          const sym = SYMBOLS[cmd];
          if (!sym) return null;
          if (cmd === "quad" || cmd === "qquad" || cmd === " " || cmd === "," || cmd === ";" || cmd === ":") {
            return { ml: `<mtext>${sym}</mtext>` };
          }
          return { ml: `<mo>${esc(sym)}</mo>` };
        }
        // Fallback: render unknown command cleanly without crashing
        return { ml: `<mi mathvariant="normal">${esc(cmd)}</mi>` };
      }

      // Numbers (incl. decimal points)
      if (isDigit(ch)) {
        const start = this.pos;
        while (this.pos < this.len && (isDigit(this.src[this.pos]) || this.src[this.pos] === ".")) this.pos++;
        return { ml: `<mn>${this.src.slice(start, this.pos)}</mn>` };
      }

      // Single ASCII variable letter
      if (isLetter(ch)) {
        this.pos++;
        return { ml: `<mi>${ch}</mi>` };
      }

      // Operators and punctuation
      this.pos++;
      if (ch === "-") return { ml: "<mo>−</mo>" };
      if (ch === "'") return { ml: "<mo>′</mo>" };
      return { ml: `<mo>${esc(ch)}</mo>` };
    }
  }

  function latexToMathMLInner(tex, displayMode = false) {
    const p = new Parser(String(tex || "").trim());
    return p.parseSeq(null, displayMode);
  }

  function renderLatex(tex, displayMode = false) {
    const raw = String(tex || "").trim();
    if (!raw) return "";
    const inner = latexToMathMLInner(raw, displayMode);
    const disp = displayMode ? ' display="block"' : "";
    const mml = `<math xmlns="http://www.w3.org/1998/Math/MathML"${disp}>${inner}</math>`;
    if (displayMode) {
      const b64 = btoa(unescape(encodeURIComponent(raw)));
      return `<div class="math-block" title="LaTeX"><div class="math-scroll">${mml}</div><button class="copy-tex-btn" type="button" data-tex-b64="${b64}" title="Kopiér LaTeX-kilde">TeX</button></div>`;
    }
    return `<span class="math-inline" title="${esc(raw)}">${mml}</span>`;
  }

  /**
   * Replaces LaTeX math segments outside backtick code spans with placeholders,
   * returning { text, slots } so Markdown formatting never corrupts LaTeX.
   */
  function extractMath(src) {
    const slots = [];
    const makeSlot = (tex, display) => {
      const idx = slots.length;
      slots.push(renderLatex(tex, display));
      return `\uE000MATH${idx}\uE001`;
    };

    const s = String(src || "");
    let out = "";
    let i = 0;
    const n = s.length;
    while (i < n) {
      // Skip inline code spans `...`
      if (s[i] === "`") {
        let ticks = 0;
        while (i + ticks < n && s[i + ticks] === "`") ticks++;
        const close = s.indexOf("`".repeat(ticks), i + ticks);
        if (close !== -1) {
          out += s.slice(i, close + ticks);
          i = close + ticks;
          continue;
        }
      }
      // Display $$ ... $$
      if (s[i] === "$" && s[i + 1] === "$") {
        const close = s.indexOf("$$", i + 2);
        if (close !== -1) {
          const inner = s.slice(i + 2, close);
          if (inner.trim()) {
            out += makeSlot(inner, true);
            i = close + 2;
            continue;
          }
        }
        out += "$$";
        i += 2;
        continue;
      }
      // Display \[ ... \]
      if (s[i] === "\\" && s[i + 1] === "[") {
        const close = s.indexOf("\\]", i + 2);
        if (close !== -1) {
          const inner = s.slice(i + 2, close);
          if (inner.trim()) {
            out += makeSlot(inner, true);
            i = close + 2;
            continue;
          }
        }
      }
      // Inline \( ... \)
      if (s[i] === "\\" && s[i + 1] === "(") {
        const close = s.indexOf("\\)", i + 2);
        if (close !== -1) {
          const inner = s.slice(i + 2, close);
          if (inner.trim()) {
            out += makeSlot(inner, false);
            i = close + 2;
            continue;
          }
        }
      }
      // Escaped \$ -> literal dollar
      if (s[i] === "\\" && s[i + 1] === "$") {
        out += "\\$";
        i += 2;
        continue;
      }
      // Inline $ ... $ (conservative: no leading/trailing space, no newline, avoids currency "$50 og $60")
      if (s[i] === "$" && i + 1 < n && s[i + 1] !== " " && s[i + 1] !== "\n" && s[i + 1] !== "$") {
        let j = i + 1;
        let found = -1;
        while (j < n && s[j] !== "\n") {
          if (s[j] === "\\" && j + 1 < n) {
            j += 2;
            continue;
          }
          if (s[j] === "$") {
            const prev = s[j - 1];
            const next = j + 1 < n ? s[j + 1] : "";
            const inner = s.slice(i + 1, j);
            // Reject trailing space, pure digits+currency ranges ("$50 og $60"), or immediately followed by digit
            const looksCurrency = /^\d+(?:[.,]\d+)?\s+[a-zA-ZæøåÆØÅ]/.test(inner);
            if (prev !== " " && !/\d/.test(next) && inner.trim() && !looksCurrency) {
              found = j;
              break;
            }
            break;
          }
          j++;
        }
        if (found !== -1) {
          out += makeSlot(s.slice(i + 1, found), false);
          i = found + 1;
          continue;
        }
      }
      out += s[i++];
    }
    return { text: out, slots };
  }

  function restoreMath(html, slots) {
    if (!slots || !slots.length) return html;
    return String(html).replace(/\uE000MATH(\d+)\uE001/g, (_, idx) => slots[Number(idx)] || "");
  }

  const api = { renderLatex, extractMath, restoreMath };
  if (typeof window !== "undefined") window.MuseMath = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
