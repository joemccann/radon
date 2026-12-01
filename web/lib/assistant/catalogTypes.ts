export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export type Capability =
  | "read"
  | "read.spawn"
  | "mutate.workspace"
  | "mutate.trading"
  | "admin"
  | "internal";

export type Surface = "fastapi" | "next";

export type CatalogOperation = {
  method: HttpMethod;
  path: string;
  capability: Capability;
  surface: Surface;
  summary: string;
  input: string;
  pattern: RegExp;
  /**
   * The Next twin of this backend action passes `operatorOnly` to
   * requireRouteAccess; the catalog client mirrors it (R-451).
   */
  operatorOnly?: boolean;
};
