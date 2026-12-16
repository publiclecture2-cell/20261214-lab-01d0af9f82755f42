const byId = id => document.getElementById(id);
async function showCards() {
    const status = byId("reader-status");
    try {
        const response = await fetch("/cardnews/data");
        if (!response.ok) throw Error();
        const publication = await response.json();
        if (!publication) {
            status.textContent = "아직 배포된 카드뉴스가 없습니다.";
            return;
        }
        let index = 0;
        const image = byId("reader-image"), caption = byId("reader-caption");
        const previous = byId("reader-prev"), next = byId("reader-next");
        byId("reader-title").textContent = publication.title || "카드뉴스";
        const source = byId("reader-source");
        if (/^https?:\/\//i.test(publication.source)) {
            source.href = publication.source;
            source.hidden = false;
        }
        function show() {
            image.src = `/cardnews/images/${publication.id}/${index + 1}.png`;
            caption.textContent = publication.captions[index] || "";
            image.alt = caption.textContent ? "" : `카드뉴스 ${index + 1}장`;
            byId("reader-page").textContent = `${index + 1} / 4`;
            previous.disabled = index === 0;
            next.disabled = index === 3;
        }
        previous.onclick = () => {if (index > 0) {index--;show();}};
        next.onclick = () => {if (index < 3) {index++;show();}};
        status.hidden = true;
        byId("reader-cards").hidden = false;
        show();
    } catch {
        status.textContent = "카드뉴스를 불러오지 못했습니다. 잠시 뒤 다시 열어 주세요.";
    }
}
showCards();
