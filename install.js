const installButton = document.getElementById("install-app");
let installRequest;

window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    installRequest = event;
    installButton.hidden = false;
});

installButton.addEventListener("click", async () => {
    const request = installRequest;
    if (!request) return;
    installRequest = undefined;
    installButton.hidden = true;
    try {
        await request.prompt();
    } catch {
        // The browser-menu instructions remain available.
    }
});

window.addEventListener("appinstalled", () => {
    installRequest = undefined;
    installButton.hidden = true;
});
