// Tiny shared app state (no framework): the signed-in user and a few cross-view hooks.
export const state = { user: null, health: {}, hooks: { refreshNotifications: () => {} } };
export const isStaff = () => state.user && (state.user.role === "ADMIN" || state.user.role === "LEAD");
export const isAdmin = () => state.user && state.user.role === "ADMIN";
export const isClient = () => state.user && state.user.role === "CLIENT";
export const navigate = (path) => { location.hash = "#" + path; };
export const dueToIso = (dateStr) => new Date(`${dateStr}T17:00:00`).toISOString();
