// Activity categories, defined once in groundcovered/sports.py and served by /api/categories.
import { api } from "./api.js";

const FALLBACK = { key: "other", label: "Other", noun: "activity", measure: "time", glow: "#b8c8c2", chart: "#6f7d78", icon: null, count: 0 };
let list = [];

export const cats = {
  async load() { list = await api.categories(); return list; },
  get all() { return list; },
  get(key) { return list.find((c) => c.key === key) || list.find((c) => c.key === "other") || FALLBACK; },
  /** Index into the registry order; used as the route "type" for colours and toggles. */
  index(key) { const i = list.findIndex((c) => c.key === key); return i < 0 ? Math.max(0, list.length - 1) : i; },
  /** Categories this athlete actually has. */
  present() { return list.filter((c) => c.count > 0); },
  hasDistance(key) { return this.get(key).measure !== "time"; },
};
