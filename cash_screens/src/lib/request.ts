export enum HttpMethod {
  GET = "GET",
  POST = "POST",
  PUT = "PUT",
}

interface ApiRoute {
  method: HttpMethod;
  path: string;
  TRequest?: unknown;
  TResponse: unknown;
}

export function Type<T>(): T {
  return {} as T;
}

type ExtractRouteParams<T extends string> =
  T extends `${infer _Start}{${infer Param}}${infer Rest}`
    ? Param | ExtractRouteParams<Rest>
    : never;

type PathParams<T extends string> = {
  [_ in ExtractRouteParams<T>]: string;
};

interface ApiCallOptions<Route extends ApiRoute> {
  pathParams: PathParams<Route["path"]>;
  queryParams?: Record<string, string | number>;
  body?: Route["TRequest"];
  signal?: AbortSignal;
}

async function request<Route extends ApiRoute>(
  route: Route,
  options: ApiCallOptions<Route>,
): Promise<Route["TResponse"]> {
  const token = localStorage.getItem("care_access_token");
  if (!token) throw new Error("No authenticated CARE session");

  let path = route.path;
  for (const [name, value] of Object.entries(options.pathParams)) {
    path = path.replace(`{${name}}`, encodeURIComponent(String(value)));
  }
  const url = new URL(path, window.CARE_API_URL);
  for (const [name, value] of Object.entries(options.queryParams ?? {})) {
    url.searchParams.set(name, String(value));
  }

  const response = await fetch(url, {
    method: route.method,
    signal: options.signal,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(options.body),
  });
  if (!response.ok) {
    throw Object.assign(new Error("CARE cash request failed"), {
      status: response.status,
    });
  }
  return response.json();
}

export const query = <Route extends ApiRoute>(
  route: Route,
  options: ApiCallOptions<Route>,
) => {
  return ({ signal }: { signal: AbortSignal }) =>
    request(route, { ...options, signal });
};

export const mutate = <Route extends ApiRoute>(
  route: Route,
  options: ApiCallOptions<Route>,
) => {
  return (body: Route["TRequest"]) => request(route, { ...options, body });
};
