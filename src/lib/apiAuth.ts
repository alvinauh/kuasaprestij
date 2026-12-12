import { supabase } from "@/integrations/supabase/client";

// Attach the signed-in user's Supabase token to every call to our API, so the backend can
// check that a student only reads/writes their own data. ~85 call sites use plain fetch();
// patching fetch once keeps them all covered, including ones added later.
const API_HOSTS = [
  import.meta.env.VITE_API_BASE_URL ?? "https://api.skor.space",
  import.meta.env.VITE_API_URL ?? "https://api.skor.space",
].map((u) => {
  try {
    return new URL(u as string).origin;
  } catch {
    return "";
  }
}).filter(Boolean);

let installed = false;

export function installApiAuth() {
  if (installed || typeof window === "undefined" || typeof window.fetch !== "function") return;
  installed = true;
  const original = window.fetch.bind(window);

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    let origin = "";
    try {
      origin = new URL(url, window.location.href).origin;
    } catch {
      /* not a URL we care about */
    }
    if (!API_HOSTS.includes(origin)) return original(input, init);

    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
    if (!headers.has("Authorization")) {
      try {
        const { data } = await supabase.auth.getSession();
        const token = data.session?.access_token;
        if (token) headers.set("Authorization", `Bearer ${token}`);
      } catch {
        /* offline or no session: send without a token */
      }
    }
    return original(input, { ...init, headers });
  };
}
