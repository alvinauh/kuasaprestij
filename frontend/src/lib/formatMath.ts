// Display-only text clean-up for generated questions and feedback.
//
// Generated text sometimes contains LaTeX-ish markup ("f^{-1}(x)", "x^2", "\frac{a}{b}", "$...$") or an
// option that already starts with its own letter ("A) x = 2"). Phones showed it raw. This converts the
// common cases to Unicode (x², f⁻¹(x), a/b, √) WITHOUT changing the underlying data: the text that is
// submitted as the answer must stay exactly what the server stored, so only call these when rendering.

const SUP: Record<string, string> = {
  "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
  "+": "⁺", "-": "⁻", "−": "⁻", "=": "⁼", "(": "⁽", ")": "⁾", n: "ⁿ", i: "ⁱ", x: "ˣ", y: "ʸ", a: "ᵃ", b: "ᵇ",
  c: "ᶜ", k: "ᵏ", m: "ᵐ", t: "ᵗ", T: "ᵀ",
};
const SUB: Record<string, string> = {
  "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
  "+": "₊", "-": "₋", "−": "₋", "=": "₌", "(": "₍", ")": "₎", n: "ₙ", i: "ᵢ", x: "ₓ", a: "ₐ", e: "ₑ", o: "ₒ",
  m: "ₘ", k: "ₖ", t: "ₜ",
};

const COMMANDS: [RegExp, string][] = [
  [/\\times(?![A-Za-z])/g, "×"], [/\\div(?![A-Za-z])/g, "÷"], [/\\pm(?![A-Za-z])/g, "±"], [/\\cdot(?![A-Za-z])/g, "·"],
  [/\\leq?(?![A-Za-z])/g, "≤"], [/\\geq?(?![A-Za-z])/g, "≥"], [/\\neq(?![A-Za-z])/g, "≠"], [/\\approx(?![A-Za-z])/g, "≈"],
  [/\\pi(?![A-Za-z])/g, "π"], [/\\theta(?![A-Za-z])/g, "θ"], [/\\alpha(?![A-Za-z])/g, "α"], [/\\beta(?![A-Za-z])/g, "β"], [/\\Delta(?![A-Za-z])/g, "Δ"],
  [/\\lambda(?![A-Za-z])/g, "λ"], [/\\mu(?![A-Za-z])/g, "μ"], [/\\omega(?![A-Za-z])/g, "ω"], [/\\Omega(?![A-Za-z])/g, "Ω"], [/\\infty(?![A-Za-z])/g, "∞"],
  [/\\(?:le|leqslant)(?![A-Za-z])/g, "≤"], [/\\(?:ge|geqslant)(?![A-Za-z])/g, "≥"], [/\\ne(?![A-Za-z])/g, "≠"], [/\\sim(?![A-Za-z])/g, "∼"],
  [/\\gamma(?![A-Za-z])/g, "γ"], [/\\delta(?![A-Za-z])/g, "δ"], [/\\epsilon(?![A-Za-z])|\\varepsilon(?![A-Za-z])/g, "ε"], [/\\sigma(?![A-Za-z])/g, "σ"],
  [/\\Sigma(?![A-Za-z])|\\sum(?![A-Za-z])/g, "Σ"], [/\\phi(?![A-Za-z])|\\varphi(?![A-Za-z])/g, "φ"], [/\\rho(?![A-Za-z])/g, "ρ"], [/\\tau(?![A-Za-z])/g, "τ"],
  [/\\int(?![A-Za-z])/g, "∫"], [/\\partial(?![A-Za-z])/g, "∂"], [/\\nabla(?![A-Za-z])/g, "∇"], [/\\angle(?![A-Za-z])/g, "∠"], [/\\perp(?![A-Za-z])/g, "⊥"],
  [/\\parallel(?![A-Za-z])/g, "∥"], [/\\triangle(?![A-Za-z])/g, "△"], [/\\in(?![A-Za-z])/g, "∈"], [/\\notin(?![A-Za-z])/g, "∉"],
  [/\\subseteq(?![A-Za-z])/g, "⊆"], [/\\subset(?![A-Za-z])/g, "⊂"], [/\\cup(?![A-Za-z])/g, "∪"], [/\\cap(?![A-Za-z])/g, "∩"], [/\\emptyset(?![A-Za-z])/g, "∅"],
  [/\\(?:Rightarrow|implies)(?![A-Za-z])/g, "⇒"], [/\\(?:Leftrightarrow|iff)(?![A-Za-z])/g, "⇔"], [/\\leftrightarrow(?![A-Za-z])/g, "↔"],
  [/\\(?:cdots|ldots|dots)(?![A-Za-z])/g, "…"], [/\\(?:forall)(?![A-Za-z])/g, "∀"], [/\\exists(?![A-Za-z])/g, "∃"], [/\\propto(?![A-Za-z])/g, "∝"],
  [/\\(?:left|right|big|Big|displaystyle)(?![A-Za-z])\s?/g, ""], [/\\(?:quad|qquad)(?![A-Za-z])/g, " "], [/\\[,;:! ]/g, " "],
  [/\\%/g, "%"], [/\\(?:ln|log|sin|cos|tan|sec|csc|cot|lim|max|min)(?![A-Za-z])/g, (m: string) => m.slice(1)] as unknown as [RegExp, string],
  [/\\circ(?![A-Za-z])/g, "°"], [/\\degree(?![A-Za-z])/g, "°"], [/\\(?:rightarrow|to)(?![A-Za-z])/g, "→"], [/\\therefore(?![A-Za-z])/g, "∴"],
];

function mapAll(s: string, table: Record<string, string>): string | null {
  let out = "";
  for (const ch of s) {
    const m = table[ch];
    if (!m) return null;
    out += m;
  }
  return out;
}

const isSimple = (s: string) => /^[A-Za-z0-9.]+$/.test(s);

export function formatMath(input: string | null | undefined): string {
  if (!input) return input ?? "";
  let t = input;

  // $...$ / $$...$$ that really holds markup (not "RM5 and $10"): unwrap.
  t = t.replace(/\$\$?([^$\n]{1,120})\$\$?/g, (m, inner: string) => (/[\\^_{}]/.test(inner) ? inner : m));

  // \text{..} / \mathrm{..} etc: keep the content. Then resolve innermost-first so nested \frac/\sqrt work.
  t = t.replace(/\\(?:text|mathrm|mathbf|mathit|textbf|operatorname|mbox)\s*\{([^{}]*)\}/g, "$1");
  for (let i = 0; i < 4; i++) {
    t = t.replace(/\\d?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}/g, (_m, a: string, b: string) =>
      `${isSimple(a) ? a : `(${a})`}/${isSimple(b) ? b : `(${b})`}`);
    t = t.replace(/\\sqrt\s*\[([^\]]+)\]\s*\{([^{}]+)\}/g, (_m, n: string, a: string) =>
      `${mapAll(n, SUP) ?? `${n}-th root of `}√${isSimple(a) ? a : `(${a})`}`);
    t = t.replace(/\\sqrt\s*\{([^{}]+)\}/g, (_m, a: string) => (isSimple(a) ? `√${a}` : `√(${a})`));
  }
  for (const [re, rep] of COMMANDS) t = t.replace(re, rep);

  // Superscripts: x^{-1}, x^2, x^n  (only when every character has a Unicode form)
  t = t.replace(/\^\{([^{}]+)\}/g, (m, e: string) => mapAll(e, SUP) ?? m);
  t = t.replace(/\^(-?[0-9]+|[nxyabckmtT])(?![A-Za-z0-9])/g, (m, e: string) => mapAll(e, SUP) ?? m);
  // Subscripts after a letter/digit/paren: a_n, x_{1}, H_2 O (not snake_case words)
  t = t.replace(/(?<=[A-Za-z0-9)])_\{([^{}]+)\}/g, (m, e: string) => mapAll(e, SUB) ?? m);
  t = t.replace(/(?<=[A-Za-z0-9)])_([0-9]+)/g, (m, e: string) => mapAll(e, SUB) ?? m);
  t = t.replace(/(?<=[A-Za-z0-9)])_([nixaeomkt])(?![A-Za-z0-9])/g, (m, e: string) => mapAll(e, SUB) ?? m);

  // Stray braces left over from {…} groups
  t = t.replace(/\{([^{}]*)\}/g, "$1");
  return t;
}

/** "A) x = 2" -> "x = 2". The exam card/option button already shows the letter. Display only. */
export function cleanOption(text: string | null | undefined): string {
  return (text ?? "").replace(/^\s*\(?[A-Da-d][).:]{1,2}\s+/, "");
}

/** Convenience: strip a baked-in option letter, then format maths. */
export const displayOption = (text: string | null | undefined) => formatMath(cleanOption(text));
