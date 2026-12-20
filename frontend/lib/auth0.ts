import { Auth0Client } from "@auth0/nextjs-auth0/server";

export function apiAudience(): string | undefined {
  const audience = process.env.AUTH0_AUDIENCE?.trim();
  return audience ? audience : undefined;
}

const audience = apiAudience();

export const auth0 = new Auth0Client({
  authorizationParameters: {
    scope: "openid profile email",
    ...(audience ? { audience } : {}),
  },
});
