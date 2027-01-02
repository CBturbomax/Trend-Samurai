# 작업 전에 읽을 것

규칙은 `README.md` 에 있다. 먼저 읽는다.

**새 HTML 화면은 처음부터 쇼군 공통 움직임을 넣고 만든다.** `<head>` 에 이 한 줄을 넣는다. 빠뜨리면 그 화면만 딱딱하게 나온다.

```html
<script async src="https://shogun-cb.github.io/common/motion.js"></script>
```

- 차트가 나타나는 움직임, 미끄러지는 탭, `/` 찾기, 차트 그림 복사, 누르는 느낌, 끌면 뜨는 변화율이 모두 이 한 줄에 들어 있다. 여기서 따로 만들지 않는다.
- 메뉴는 `nav#nav`, 차트는 제목(`h2`~`h4`)이 든 `.card` 안에, 말풍선 줄에는 `data-n`(이름)·`data-v`(반올림 전 값)를 달면 저절로 맞물린다.
- 자세한 것은 쇼군 저장소(Shogun-CB/shogun-cb.github.io) `README.md` 의 `common/` 항목.

더우인처럼 `app/main.py` 의 `_shell` 로 내보내는 화면은 빠뜨려도 서버가 붙인다.
