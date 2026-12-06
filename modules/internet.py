import os
from typing import List, Optional
from urllib.parse import urlparse, parse_qs, urljoin

import cloudscraper
import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as cc_request

from schemas import InternetSearchResult, ParsedPage, ButtonElement, MediaElement, TextBlock


class InternetSearch:
    name = "internet"

    def __init__(self, config):
        self.pages_folder = "..\\akima_folder\\download_from_pages"
        self.cl_session = cloudscraper.Session()
        self._prepare_folder()

    def get_tools(self):
        return [self.search_in_duck_duck_go, self.try_to_extract_info_from_webpage, self.get_raw_page,
                self.download_file]

    def prompt_block(self) -> str:
        return """
## INTERNET
- `search_in_duck_duck_go` for search something in internet
- `try_to_extract_info_from_webpage` extract page info into ParsedPage
- `get_raw_page` return raw page text if try_to_extract_info_from_webpage doesnt work
- `download_file` download file by url and save it into your folder if name giving     """

    @staticmethod
    def is_enabled(config) -> bool:
        return config.enable_internet

    def _prepare_folder(self):
        os.makedirs(self.pages_folder, exist_ok=True)

    def _make_request(self, method: str, url: str, headers: dict = None, cookies: dict = None, clf=False):

        if not clf:
            try:
                if method == 'get':
                    response = cc_request.get(url, timeout=10, impersonate="chrome")
                else:
                    response = cc_request.post(url, timeout=10, impersonate="chrome")
                response.raise_for_status()

                return response
            except Exception:
                pass

        if method == 'get':
            response = self.cl_session.get(url, timeout=10)
        else:
            response = self.cl_session.post(url, timeout=10)
        return response

    def _get_search_ddg(self, query, page=1):
        url = f"https://duckduckgo.com/html/?q={requests.utils.quote(query)}&s={(page - 1) * 10}"

        page_html = self._make_request('get', url)

        soup = BeautifulSoup(page_html.text, 'html.parser')

        results = soup.find_all('div', {'class': 'result results_links results_links_deep web-result'})

        r = []
        for div in results:
            a_obj = div.find('a', {'class': 'result__a'})
            title = a_obj.getText().strip()
            url = a_obj.attrs['href']

            parsed_url = urlparse(url)
            params = parse_qs(parsed_url.query)

            # 2. Достаем параметр 'uddg' и декодируем
            target_url = params['uddg'][0]

            result__snippet = div.find('a', {'class': 'result__snippet'})
            description = result__snippet.getText().strip()
            r.append(InternetSearchResult(title=title, description=description, url=target_url))
        return r

    def _extract_page(self, url):
        page_html = self._make_request('get', url)
        soup = BeautifulSoup(page_html.text, 'html.parser')

        page_title_obj = soup.find("title")
        title = page_title_obj.getText().strip() if page_title_obj else None
        parsed_page = ParsedPage(url=url, title=title)
        target_tags = ['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'a', 'button', 'img']

        for tag in soup.find_all(target_tags):
            text = tag.getText().strip()
            tag_name = tag.name

            if not text and tag_name != 'img':
                continue

            # Обрабатываем КНОПКИ и ССЫЛКИ
            if tag_name in ['a', 'button']:
                url_attr = tag.attrs.get('href')
                if url_attr and not url_attr.startswith(('javascript:', '#')):
                    # Превращаем относительную ссылку в абсолютную
                    absolute_href = urljoin(url, url_attr)

                    parsed_page.elements.append(ButtonElement(
                        tag=tag_name,
                        text=text,
                        url=absolute_href,  # Используем полный URL
                        is_link=(tag_name == 'a')
                    ))

            # Обрабатываем КАРТИНКИ
            elif tag_name == 'img':
                src = tag.attrs.get('src') or tag.attrs.get('data-src')
                if src:
                    # Превращаем относительный путь к картинке в абсолютный
                    absolute_src = urljoin(url, src)

                    parsed_page.elements.append(MediaElement(
                        tag=tag_name,
                        text=tag.attrs.get('alt', '').strip(),
                        src_url=absolute_src,  # Используем полный URL
                        alt_text=tag.attrs.get('alt')
                    ))

            # Обрабатываем ТЕКСТ и ЗАГОЛОВКИ
            elif tag_name in ['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6']:
                is_header = tag_name.startswith('h')
                header_level = int(tag_name[1]) if is_header else None

                parsed_page.elements.append(TextBlock(
                    tag=tag_name,
                    text=text,
                    is_header=is_header,
                    header_level=header_level
                ))
        return parsed_page

    def search_in_duck_duck_go(self, query: str, page: int = 1) -> List[InternetSearchResult]:
        """Allow you to search some information in internet using Duck Duck Go search engine
        :arg query - your string request for search, q=...
        :arg page - on one page max 10 InternetSearchResult, increase page to get next 10 results
        """
        try:
            return self._get_search_ddg(query, page)
        except Exception as e:
            return f"Erorr: {str(e)}"

    def try_to_extract_info_from_webpage(self, url) -> ParsedPage:
        """Try to get summary information from webpage.
        This is done so that you don't have to analyze the entire web page.
        If this doesn't work, you can try to get the entire web page.
        :arg url - webpage url"""
        return self._extract_page(url)

    def get_raw_page(self, url):
        """Get raw text of web page"""
        return self._make_request('get', url).text

    def download_file(
            self,
            url: str,
            filename: Optional[str] = None) -> Optional[bytes]:
        """
        Скачивает файл по URL.
        Если передан filename, сохраняет файл на диск и возвращает путь до него.
        Если filename не передан, возвращает объект bytes.
        """
        # Делаем GET-запрос через ваш существующий метод
        response = self._make_request('get', url)

        if not response or not response.content:
            if response.text:
                return response.text
            else:
                response.status_code

        if not filename:
            return response.content
        domain = urlparse(url).netloc
        if domain.startswith(":"):
            domain = domain[2:]

        save_path = os.path.join(self.pages_folder, domain)
        os.makedirs(save_path, exist_ok=True)
        full_filepath = os.path.join(save_path, filename)

        with open(full_filepath, 'wb') as f:
            f.write(response.content)

        return os.path.abspath(full_filepath)


if __name__ == "__main__":
    iss = InternetSearch(None)

    # print(iss.try_to_extract_info_from_webpage("https://pkg.go.dev/github.com/sovamorco/dca/cmd"))
    print(iss.download_file(
        'https://api.a0.dev/assets/image?text=anime%20girl%20without%20clothes&aspect=1:1&seed=34'))
