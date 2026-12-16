const form = document.querySelector("#login");
form.addEventListener("submit", async event => {
    event.preventDefault();
    const status = document.querySelector("#status");
    try {
        const response = await fetch("/admin/login", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({password: form.elements.password.value})
        });
        if (!response.ok) throw new Error("로그인에 실패했습니다. 비밀번호를 확인해 주세요.");
        location.reload();
    } catch (error) {
        status.textContent = error.message;
    }
});
