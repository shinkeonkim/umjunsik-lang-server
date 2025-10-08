import sys
import socket, time, mimetypes, os
from pathlib import Path

def _http_date_gmt():
    return time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime())

class Umjunsik:
    def __init__(self):
        self.data = [0]*256
        # --- 네트워크/HTTP 상태 ---
        self._sockets = {}                    # fd(int) -> socket.socket
        self._listener = None                 # listener fd
        self._client = None                   # client fd
        self._last_req = b""                  # 마지막 수신 원문
        self._last_path = "/"                 # 마지막 요청 경로
        self._whitelist_root = os.path.abspath("public")  # 정적 루트

    def toNumber(self, code):
        tokens = code.split(' ')
        result = 1
        for token in tokens:
            num = (self.data[token.count('어') - 1] if token.count('어') else 0) + token.count('.') - token.count(',')
            result *= num
        return result

    @staticmethod
    def type(code):
        if code == '':
            return None
        # 무 다음에 '반드시' 공백
        if code.startswith('무 '):
            return 'MU'
        if '동탄' in code:
            return 'IF'
        if '준' in code:
            return 'MOVE'
        if '화이팅!' in code:
            return 'END'
        if '식' in code and '?' in code:
            return 'INPUT'
        if '식' in code and '!' in code:
            return 'PRINT'
        if '식' in code and 'ㅋ' in code:
            return 'PRINTASCII'
        if '엄' in code:
            return 'DEF'

    def _net_listen(self, port:int):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", int(port)))
        s.listen(128)
        fd = s.fileno()
        self._sockets[fd] = s
        self._listener = fd
        return fd

    def _net_accept(self):
        if self._listener is None:
            raise RuntimeError("listener not ready")
        ls = self._sockets[self._listener]
        c, addr = ls.accept()
        c.setblocking(True)
        cfd = c.fileno()
        self._sockets[cfd] = c
        self._client = cfd
        return (cfd, f"{addr[0]}:{addr[1]}")

    def _net_recv(self, n=65536):
        if self._client is None:
            raise RuntimeError("client not ready")
        b = self._sockets[self._client].recv(int(n))
        self._last_req = b
        # 요청을 받을 때 경로 파싱
        self._parse_req_line()
        return b

    def _net_sendall(self, b:bytes):
        if self._client is None:
            raise RuntimeError("client not ready")
        if isinstance(b, str):
            b = b.encode('utf-8')
        self._sockets[self._client].sendall(b)

    def _net_close_client(self):
        if self._client is not None:
            s = self._sockets.pop(self._client, None)
            try:
                if s: s.close()
            finally:
                self._client = None

    def _parse_req_line(self):
        head, _, _ = self._last_req.partition(b"\r\n\r\n")
        if not head:
            return ("GET", "/", "HTTP/1.1")
        first = head.split(b"\r\n", 1)[0]
        try:
            m, p, v = first.decode('latin-1').split(" ")
            self._last_path = p  # 경로 저장
            return (m, p, v)
        except Exception:
            return ("GET", "/", "HTTP/1.1")

    def _resp_start(self, status:int, reason:str, headers:dict):
        status_line = f"HTTP/1.1 {status} {reason}\r\n"
        base = {
            "Date": _http_date_gmt(),
            "Server": "umjunsik/py",
            "Connection": "close"
        }
        base.update(headers or {})
        hdrs = "".join([f"{k}: {v}\r\n" for k,v in base.items()])
        self._net_sendall(status_line + hdrs)

    def _resp_text(self, status:int, text:str, ctype="text/plain; charset=utf-8"):
        body = text.encode('utf-8')
        reason = {200:"OK",404:"Not Found",403:"Forbidden",500:"Internal Server Error"}.get(status,"OK")
        header = {"Content-Type": ctype, "Content-Length": str(len(body))}
        
        self._resp_start(status, reason,header)
        self._net_sendall(b"\r\n")
        self._net_sendall(body)

    def _resp_file(self, fs_path:str):
        abspath = os.path.abspath(fs_path)
        # 정적 루트 아래만 허용
        if not abspath.startswith(self._whitelist_root + os.sep):
            self._resp_text(403, "forbidden")
            return
        p = Path(abspath)
        if (not p.exists()) or (not p.is_file()):
            self._resp_text(404, "not found")
            return
        b = p.read_bytes()
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        self._resp_start(200, "OK", {"Content-Type": ctype, "Content-Length": str(len(b))})
        self._net_sendall(b"\r\n")
        self._net_sendall(b)

    # ---------- 한 줄 실행 ----------
    def compileLine(self, code):
        if code == '':
            return None
        TYPE = self.type(code)

        if TYPE == 'DEF':
            var, cmd = code.split('엄')
            self.data[var.count('어')] = self.toNumber(cmd)

        elif TYPE == 'END':
            print(self.toNumber(code.split('화이팅!')[1]), end='')
            sys.exit()

        elif TYPE == 'INPUT':
            self.data[code.replace('식?', '').count('어')] = int(input())

        elif TYPE == 'PRINT':
            print(self.toNumber(code[1:-1]), end='')

        elif TYPE == 'PRINTASCII':
            value = self.toNumber(code[1:-1])
            print(chr(value) if value else '\n', end='')

        elif TYPE == 'IF':
            cond, cmd = code.replace('동탄', '').split('?')
            if self.toNumber(cond) == 0:
                return cmd

        elif TYPE == 'MOVE':
            return self.toNumber(code.replace('준', ''))

        elif TYPE == 'MU':
            # 무 다음은 반드시 공백, 그 뒤는 정확한 서브 구문 고정
            # code = "무 <sub> [args...]"
            rest = code[2:].lstrip()  # '무 ' 제거
            # 서브 명령 정확 매칭
            if rest.startswith('히려 좋아'):
                # 형식: 무 히려 좋아 <숫자표현>
                arg = rest[len('히려 좋아'):].strip()
                port = self.toNumber(arg) if arg else 8080
                self._net_listen(port)

            elif rest == '들어볼게':
                self._net_accept()

            elif rest.startswith('받았어'):
                # 형식: 무 받았어 [<숫자표현>]
                arg = rest[len('받았어'):].strip()
                n = self.toNumber(arg) if arg else 65536
                n = n if n > 0 else 65536
                self._net_recv(n)

            elif rest.startswith('이스 '):
                # 형식: 무 이스 <숫자표현> <본문문자열>
                payload = rest[len('이스 '):]
                if not payload:
                    self._resp_text(500, "bad request")
                else:
                    if ' ' in payload:
                        num_expr, msg = payload.split(' ', 1)
                    else:
                        num_expr, msg = payload, ''
                    status = self.toNumber(num_expr)
                    self._resp_text(status, msg)

            elif rest.startswith('쁘지 않아'):
                # 형식: 무 쁘지 않아 [<경로>]
                # 경로가 없으면 요청된 경로(_last_path) 사용
                path = rest[len('쁘지 않아'):].strip()
                if not path:
                    # _last_path에서 / 제거하고 빈 경로면 index.html
                    req_path = self._last_path.lstrip('/')
                    if not req_path:
                        req_path = 'index.html'
                    # public 폴더 내의 파일로 서빙
                    self._resp_file(os.path.join(self._whitelist_root, req_path))
                else:
                    # 명시적 경로가 주어진 경우 그대로 사용
                    self._resp_file(path)

            elif rest == '자식':
                self._net_close_client()

            elif rest == '친 판단':
                m, p, v = self._parse_req_line()
                self._resp_text(200, f"{m} {p} {v}")

            # 그 외는 무시

    def compile(self, code, check=True, errors=100000):
        jun = False
        recode = ''
        spliter = '\n' if '\n' in code else '~'
        code = code.rstrip().split(spliter)
        if check and (code[0].replace(" ","") != '어떻게' or code[-1] != '이 사람이름이냐ㅋㅋ' or not code[0].startswith('어떻게')):
            raise SyntaxError('어떻게 이게 엄랭이냐!')
        index = 0
        error = 0
        while index < len(code):
            errorline = index
            c = code[index].strip()
            res = self.compileLine(c)
            if jun:
                jun = False
                code[index] = recode
            if isinstance(res, int):
                index = res-2
            if isinstance(res, str):
                recode = code[index]
                code[index] = res
                index -= 1
                jun = True

            index += 1
            error += 1
            if error == errors:
                raise RecursionError(str(errorline+1) + '번째 줄에서 무한 루프가 감지되었습니다.')

    def compilePath(self, path):
        with open(path, encoding='UTF-8') as file:
            code = ''.join(file.readlines())
            self.compile(code)


def main():
    if len(sys.argv) != 2:
        print("Usage: umjunsik <filename.umm>")
        sys.exit(1)
    filename = sys.argv[1]
    with open(filename, "r", encoding="UTF-8") as file:
        code = file.read()
    interpreter = Umjunsik()
    interpreter.compile(code)

if __name__ == "__main__":
    main()
