export function csrfHeaders(): Record<string, string> {
  const token = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1];
  return token ? { 'X-CSRFToken': token } : {};
}
