import { useCallback, useEffect, useRef, useState } from "react";
import type { AppConfig, Desk, EvalReport, Metrics, NewRequest, Notice, Preview, RequestEvent, RequestItem, ReviewPayload, Status } from "./types";

async function http<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, { headers: { "Content-Type": "application/json" }, ...init });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : res.status === 422 ? "Revisa los datos del formulario." : `Error ${res.status}`);
  }
  return res.json() as Promise<T>;
}

const PAGE = 200; // el máximo que admite la API

export const api = {
  config: () => http<AppConfig>("/config"),
  metrics: () => http<Metrics>("/metrics"),
  desk: () => http<Desk>("/metrics/desk"),
  notifications: () => http<Notice[]>("/notifications"),
  // shortcut: el panel cuenta y filtra en el navegador, así que baja todas las páginas; con miles de solicitudes, filtrar en la API.
  listRequests: async (status?: Status) => {
    const byId = new Map<number, RequestItem>(); // si entra una nueva entre páginas, la última de una se repite en la siguiente
    for (let offset = 0; ; offset += PAGE) {
      const page = await http<RequestItem[]>(`/requests?limit=${PAGE}&offset=${offset}${status ? `&status=${status}` : ""}`);
      page.forEach((r) => byId.set(r.id, r));
      if (page.length < PAGE) return [...byId.values()];
    }
  },
  evalReports: () => http<EvalReport[]>("/eval"),
  createRequest: (data: NewRequest) => http<RequestItem>("/requests", { method: "POST", body: JSON.stringify(data) }),
  preview: (body: string) => http<Preview>("/classify/preview", { method: "POST", body: JSON.stringify({ body }) }),
  work: (id: number, action: "take" | "resolve", actor: string) =>
    http<RequestItem>(`/requests/${id}/work`, { method: "POST", body: JSON.stringify({ action, actor }) }),
  events: (id: number) => http<RequestEvent[]>(`/requests/${id}/events`),
  reclassify: (id: number) => http<RequestItem>(`/requests/${id}/reclassify`, { method: "POST" }),
  review: (id: number, data: ReviewPayload) =>
    http<RequestItem>(`/requests/${id}/review`, { method: "POST", body: JSON.stringify(data) }),
};

export function useLoad<T>(fn: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const sent = useRef(0);
  const applied = useRef(0);

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(() => {
    const n = ++sent.current;
    // Una respuesta lenta no pisa la de una petición posterior: nada la corregiría después.
    const settle = (apply: () => void) => {
      if (n < applied.current) return;
      applied.current = n;
      apply();
    };
    setLoading(true);
    fn()
      .then((d) => settle(() => (setData(d), setError(null))))
      .catch((e: Error) => settle(() => setError(e.message)))
      .finally(() => n === sent.current && setLoading(false));
  }, deps);

  useEffect(run, [run]);
  return { data, error, loading, reload: run };
}
