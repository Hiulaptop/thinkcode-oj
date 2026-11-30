# ThinkAlgo problem package v2

Trạng thái: đề xuất. Phạm vi: định dạng ZIP do ThinkAlgo Labs xuất ra và OJ nhận
qua luồng "Điền dữ liệu từ ZIP" (`/problems/create`, `action=load_package`;
`/problems/import-zip/` redirect về đây).

Mục tiêu: chỉ cần upload một lần, OJ lấy metadata từ `manifest.json` và người dùng
không phải gõ lại. Người dùng vẫn xem lại form và bấm Create như hiện nay; gói
không bao giờ tự tạo hoặc tự công khai bài.

Code OJ liên quan:

- Đọc gói: `judge/utils/problem_package.py::inspect_package` (luồng web) và
  `judge/problem_authoring/packages.py::_inspect` (authoring service).
- Draft và xác nhận: `judge/utils/problem_package_import.py`
  (`create_draft` -> `confirm_import`), điền sẵn form ở
  `judge/views/problem.py::ProblemCreate` (`post` với `load_package`, `get_initial`).
- Model: `Problem` (`judge/models/problem.py`), `ProblemData`, `ProblemTestCase`,
  `CHECKERS`, `CUSTOM_CHECKERS` (`judge/models/problem_data.py`),
  `ProblemPackageImport.manifest` (JSONField chứa kết quả inspect).
- Sinh `init.yml`: `judge/utils/problem_data.py::ProblemDataCompiler`.

## 1. Tương thích ngược

- ZIP không có `manifest.json` là gói v1 và được xử lý đúng như hiện nay: tên lấy
  từ heading `# ...`, giới hạn lấy từ regex tiếng Việt trong `statement.md`, các
  test được ghép cặp từ `tests/*.in|.out` theo thứ tự tự nhiên, mỗi test 1 điểm,
  checker `standard`, và `editorial.md` vẫn bắt buộc như trước.
- ZIP có `manifest.json` ở root gói là gói v2. Mọi quy tắc v1 vẫn áp dụng, trừ
  những điểm được ghi rõ trong tài liệu này. Manifest bổ sung metadata và có thể
  khai báo rõ danh sách test.
- Không thay đổi giới hạn kích thước, kiểm tra an toàn đường dẫn (cấm `..`, `\`,
  `:`, đường dẫn tuyệt đối, symlink, entry mã hoá, entry trùng tên) hay số entry:
  - ZIP nén ≤ 100 MiB (`PROBLEM_AUTHORING_UPLOAD_LIMIT`)
  - Tổng dung lượng giải nén ≤ 1 GiB (`PROBLEM_AUTHORING_EXPANDED_LIMIT`)
  - ≤ 10 000 entry (`PROBLEM_AUTHORING_ENTRY_LIMIT`)
  - Mỗi file văn bản (`manifest.json`, `statement.md`, `editorial.md`,
    `solution.cpp`, `checker.cpp`) ≤ 5 MiB (`PROBLEM_AUTHORING_TEXT_LIMIT`)
  - Mỗi file test ≤ 256 MiB (`PROBLEM_AUTHORING_TEST_FILE_LIMIT`)
  - Đường dẫn test tính từ root gói (ví dụ `tests/01.in`) ≤ 100 ký tự, theo
    `ProblemTestCase.input_file` (`max_length=100`)
  - Nhiều hơn `VNOJ_TESTCASE_HARD_LIMIT` (100) test thì cần quyền
    `judge.create_mass_testcases` (kiểm tra trong `confirm_import`)

## 2. Cấu trúc ZIP

Gói nằm ở root của ZIP hoặc trong đúng một thư mục bọc, như v1. "Root gói" là thư
mục chứa `statement.md`. Nếu có `manifest.json`, file này phải nằm cùng thư mục với
`statement.md`; nếu nằm ở chỗ khác thì báo lỗi.

```
<root>/
  manifest.json        # có = v2, không có = v1
  statement.md         # bắt buộc, UTF-8 (cho phép BOM), không được rỗng
  editorial.md         # v2: tuỳ chọn; v1: bắt buộc
  solution.cpp         # bắt buộc, dùng làm reference solution
  checker.cpp          # tuỳ chọn, chỉ dùng khi checker.name = "bridged"
  tests/
    01.in  01.out
    02.in  02.out
    ...
```

Quy tắc:

- `statement.md` vẫn bắt buộc. Nên giữ heading `# Tên bài` và các dòng
  `**Giới hạn thời gian:** 1 giây` / `**Giới hạn bộ nhớ:** 256 MB` để OJ chưa hỗ
  trợ v2 vẫn đọc được gói. Nếu các giá trị này khác manifest thì dùng manifest và
  hiện cảnh báo, không chặn import (xem mục 4).
- `editorial.md` là tuỳ chọn trong v2. Nếu thiếu, formset lời giải được khởi tạo
  với nội dung rỗng; nếu người duyệt để trống thì không tạo `Solution`. Nếu file
  có nhưng chỉ chứa khoảng trắng thì báo lỗi.
- `solution.cpp` vẫn bắt buộc vì `confirm_import` và worker dùng file này làm
  reference submission. v2 chỉ hỗ trợ **một** solution. Chạy nhiều solution
  (AC/WA/TLE) để dành cho phiên bản sau; v2 không nhận thư mục `solutions/` và báo
  lỗi file không hỗ trợ, để Labs không hiểu nhầm là OJ đã chạy các solution đó.
- `tests/` chỉ chứa file nằm trực tiếp trong thư mục, có đuôi `.in` hoặc `.out`,
  và được ghép cặp theo basename. Nếu manifest không có `tests`, OJ sắp theo thứ tự
  tự nhiên (`2` trước `10`). Labs nên dùng tên có số 0 đệm (`01`, `001`).
- `checker.cpp` chỉ hợp lệ khi `checker.name == "bridged"`. Có file mà checker
  khác `bridged` là lỗi; dùng `bridged` mà thiếu file cũng là lỗi.
- Mọi file khác đều gây lỗi `Unsupported file: <path>`. Đây là hành vi hiện tại
  của `problem_authoring/packages.py`. `utils/problem_package.py` hiện bỏ qua file
  lạ, nên v2 thống nhất cả hai luồng theo hướng từ chối.
- Entry thư mục (tên kết thúc bằng `/`) được bỏ qua.

## 3. Schema `manifest.json`

`manifest.json` là JSON UTF-8 (cho phép BOM), có top-level là object và kích thước
≤ 5 MiB. Key không xác định ở mọi cấp đều gây lỗi để lỗi gõ không làm mất dữ liệu
mà không ai biết. Ngoại lệ duy nhất là object `x_labs`: OJ bỏ qua nội dung của nó.

| Trường | Kiểu | Bắt buộc | Map sang OJ | Ràng buộc và ghi chú |
|---|---|---|---|---|
| `format` | string | có | (không map) | phải đúng `"thinkalgo-problem-package"` |
| `version` | integer | có | (không map) | phải đúng `2` |
| `code` | string | không | `Problem.code` | `^[a-z0-9_]+$`, ≤ 32 ký tự. Mã trùng được báo khi submit form Create, không báo lúc upload |
| `name` | string | không | `Problem.name` | 1..100 ký tự, qua `disallowed_characters_validator`. Nếu thiếu thì lấy heading `#` của statement |
| `time_limit` | number | không | `Problem.time_limit` (giây) | `DMOJ_PROBLEM_MIN_TIME_LIMIT`..`DMOJ_PROBLEM_MAX_TIME_LIMIT` (0.01..60) |
| `memory_limit` | integer | không | `Problem.memory_limit` = MB × 1024 (KB) | 1..1024 MB (`DMOJ_PROBLEM_MAX_MEMORY_LIMIT` = 1048576 KB) |
| `points` | number | không | `Problem.points` | ≥ `DMOJ_PROBLEM_MIN_PROBLEM_POINTS` (0) |
| `partial` | boolean | không | `Problem.partial` | mặc định `true` (như `get_initial`) |
| `group` | string | không | `Problem.group` qua `ProblemGroup.name` | dùng mã ID (≤ 20 ký tự), không dùng `full_name`; tên không tồn tại là lỗi |
| `types` | string[] | không | `Problem.types` qua `ProblemType.name` | mỗi phần tử là `ProblemType.name`; báo một lỗi liệt kê mọi tên không tồn tại |
| `source` | string | không | `Problem.source` | ≤ 200 ký tự, ví dụ `"ThinkAlgo Labs"` |
| `is_public` | boolean | không | (không map) | chỉ nhận `false`; `true` là lỗi. OJ luôn tạo bài private (`confirm_import` đặt `is_public=False`) |
| `solution` | object | không | xem dòng dưới | chỉ có key `language` |
| `solution.language` | string | không | chọn sẵn `reference_language`, sau đó lưu vào `ProblemPackageImport.language` | `Language.key` bắt đầu bằng `CPP` (ví dụ `CPP17`, `CPP20`); key không tồn tại là lỗi |
| `checker` | object | không | `ProblemData.checker`, `checker_args`, `custom_checker` | xem 3.1; nếu thiếu thì là `{"name": "standard"}` |
| `tests` | array | không | các dòng `ProblemTestCase` | xem 3.2; nếu thiếu thì lấy từ `tests/` như v1 |
| `origin` | object | không | `ProblemPackageImport.manifest["origin"]` | `{"url": https URL ≤ 500, "id": string ≤ 100, "exported_at": ISO-8601}`; mọi key đều tuỳ chọn. Không có field `Problem` tương ứng; trang draft hiển thị để truy vết về Labs |
| `x_labs` | object | không | bỏ qua | không gian riêng của Labs (pipeline, run id, model, ...) |

Các trường cố ý không đưa vào v2, vì OJ không map được hoặc không nên nhận từ file:

- `authors`, `curators`, `testers`: OJ luôn gán người upload làm author và curator
  (`confirm_import`). Không nhận username từ gói để tránh cấp quyền ngoài ý muốn.
- `samples`: OJ không có model riêng cho sample; sample là một phần của
  `statement.md`. Labs phải render sample vào statement.
- `tags` (OrganizationProblemTag), `organization`, `license`, `pdf_url`, các chế
  độ hiển thị, `allowed_languages`, `short_circuit`: do form hoặc editor xử lý.
- grader/interactive, file I/O, generator, `output_limit`/`output_prefix`, checker
  riêng cho từng test: chưa hỗ trợ trong v2, nên dùng giá trị mặc định.

### 3.1 `checker`

```json
{ "name": "standard" }
{ "name": "floats", "precision": 6 }
{ "name": "bridged", "type": "testlib", "file": "checker.cpp", "treat_checker_points_as_percentage": false }
```

- `name` phải thuộc `CHECKERS`: `standard`, `floats`, `floatsabs`, `floatsrel`,
  `identical`, `linecount`, `bridged`. Giá trị này map sang `ProblemData.checker`.
- `standard`, `identical`, `linecount`: không nhận thêm key nào; `checker_args` để
  rỗng.
- `floats`, `floatsabs`, `floatsrel`: `precision` bắt buộc, là integer 0..15.
  `checker_args` sẽ là `{"precision": N}`, đúng dạng mà
  `templates/problem/data.html::fill_args` sinh ra.
- `bridged`:
  - `type` phải là một giá trị của `CUSTOM_CHECKERS`. v2 chỉ nhận `testlib` (đây là
    loại Labs sinh ra); giá trị khác gây lỗi.
  - `file` bắt buộc và phải đúng là `"checker.cpp"` (file ở root gói).
  - `treat_checker_points_as_percentage` là boolean tuỳ chọn, mặc định `false`.
  - OJ lưu file vào `ProblemData.custom_checker` (`<code>/checker.cpp`, trong
    `problem_data_storage`) và đặt
    `checker_args = {"files": "checker.cpp", "lang": "CPP20", "type": "testlib"}`,
    thêm `"treat_checker_points_as_percentage": true` nếu bật. JSON này trùng với
    JSON mà editor dữ liệu bài sinh ra, nên `ProblemDataCompiler.make_checker` đọc
    được (yêu cầu đuôi cpp/pas/java và `checker_args` không rỗng).
  - Không đóng gói `testlib.h`; judge cung cấp header này.
- `ProblemTestCase.checker` để trống, tức checker áp dụng cho toàn bài.

### 3.2 `tests`

`tests` là một mảng sắp theo thứ tự chấm. Mỗi phần tử có một trong hai dạng:

```json
{ "in": "tests/01.in", "out": "tests/01.out", "points": 10, "pretest": true }
{ "batch": [ { "in": "tests/05.in", "out": "tests/05.out" },
             { "in": "tests/06.in", "out": "tests/06.out" } ],
  "points": 30, "pretest": false }
```

Đường dẫn `in`/`out` tính từ root gói và được giữ nguyên trong `tests.zip` mà OJ
tạo ra (`confirm_import` hiện tại cũng làm vậy). Cách map sang `ProblemTestCase`
dùng đúng quy ước S/C/E mà `ProblemDataCompiler` đọc:

- Test đơn sinh một case `type='C'` với `input_file`, `output_file`, `points`
  (mặc định 1) và `is_pretest` (mặc định `false`).
- Batch sinh một case `type='S'` mang `points` và `is_pretest` (không có file),
  tiếp theo là một case `type='C'` cho mỗi test con (`points=null`), và kết thúc
  bằng một case `type='E'` (không có file).
- `order` là vị trí trong danh sách phẳng đã sinh, từ 1..N.

Ràng buộc:

- `points` là integer ≥ 0 (`ProblemTestCase.points` là IntegerField). Batch bắt
  buộc có `points`; phần tử con có `points` hoặc `pretest` là lỗi.
- Batch phải có ít nhất một test, và batch không được lồng nhau.
- Tổng điểm phải > 0 (`ProblemDataCompiler` yêu cầu "Total points must be greater
  than 0"). Lỗi này phải được báo lúc upload chứ không đợi đến bước Create.
- Mỗi `in`/`out` phải tồn tại trong ZIP và nằm trực tiếp trong `tests/`, với đuôi
  `.in`/`.out` tương ứng. Mỗi file chỉ được dùng một lần.
- File test có trong ZIP nhưng không được liệt kê là lỗi
  (`unreferenced test files`), để tránh trường hợp Labs đã xoá test mà ZIP vẫn còn
  file.
- Nếu manifest không có `tests`, OJ giữ hành vi v1: mỗi cặp 1 điểm, không có
  pretest.

## 4. Quy tắc ưu tiên

Mỗi trường metadata lấy giá trị theo thứ tự ưu tiên giảm dần:

1. **Form khi bấm Create.** Người duyệt luôn có quyền quyết định cuối cùng.
2. **`manifest.json`**, nếu trường có mặt.
3. **Regex trong `statement.md`** (chỉ có `name`, `time_limit`, `memory_limit`).
4. **Giá trị mặc định của form** (`get_initial`: 256 MB, `partial=true`, group
   `Uncategorized`, type `uncategorized`), hoặc giá trị người dùng đã điền trước
   khi upload.

Với bước điền sẵn lúc upload, quy tắc gọn là **manifest > regex statement > form**.
Hiện `ProblemCreate.post` giữ lại các giá trị `code`, `points`, `source`, `group`,
`types`, `testers` mà người dùng đã nhập trước khi upload. Trong v2, manifest ghi
đè các trường này nếu manifest có trường tương ứng; nếu không có thì vẫn giữ giá
trị người dùng đã nhập.

Test, checker và ngôn ngữ của solution không nằm trên `ProblemEditForm`:

- Test và checker lấy từ manifest. Nếu manifest không khai báo thì dùng hành vi v1
  (`tests/` theo thứ tự tự nhiên, checker `standard`). Sau khi tạo bài, người dùng
  sửa ở editor dữ liệu bài như mọi bài khác.
- `solution.language` chỉ dùng để chọn sẵn ô `reference_language`; người dùng vẫn
  đổi được. Nếu manifest không có trường này thì giữ hành vi hiện tại: người dùng
  phải tự chọn.

Nếu manifest và statement có giá trị khác nhau, OJ dùng manifest và hiển thị cảnh
báo không chặn, ví dụ `manifest.time_limit (1) khác statement.md (2)`. Cảnh báo
được lưu trong `manifest["warnings"]` của draft.

## 5. Validate và thông báo lỗi

- Kiểm tra cấu trúc (bố cục ZIP, JSON, schema, kiểu, khoảng giá trị, sự tồn tại
  của file test và checker, tổng điểm) chạy trong hàm inspect, không truy cập DB,
  và ném `PackageValidationError` (luồng web) hoặc
  `AuthoringError('invalid_package', ...)` (authoring).
- Kiểm tra cần DB (`group`, `types`, `solution.language`) chạy trong `create_draft`
  trước khi lưu archive, và lỗi ném ra có cùng kiểu.
- Mã `code` bị trùng được báo bởi validation của form khi bấm Create, như hiện nay.
- Mọi lỗi manifest được gom và báo trong một lần, mỗi lỗi một dòng có tiền tố
  đường dẫn JSON. OJ không dừng ở lỗi đầu tiên.
- JSON chuẩn không có `NaN`, `Infinity`, `-Infinity`. Các hằng này bị từ chối
  với đúng câu `manifest.json: invalid JSON` (không kèm vị trí), ở mọi cấp, kể cả
  trong `x_labs`. Số tràn khi đọc thành float (ví dụ `1e400`, `-1e400`) không
  phải số hữu hạn nên trường số báo lỗi của chính trường đó, ví dụ
  `manifest.points: must be a number >= 0`,
  `manifest.time_limit: must be between 0.01 and 60 seconds`.

Ví dụ thông báo:

```
manifest.json: invalid JSON at line 4 column 2
manifest.json: must be next to statement.md
manifest: top-level must be an object
manifest.format: expected "thinkalgo-problem-package"
manifest.version: unsupported version 3 (supported: 2)
manifest.foo: unknown field
manifest.code: must match ^[a-z0-9_]+$ and be at most 32 characters
manifest.name: must be 1..100 characters
manifest.time_limit: must be between 0.01 and 60 seconds
manifest.memory_limit: must be an integer between 1 and 1024 (MB)
manifest.types: unknown problem types: dp2, graphz
manifest.group: unknown problem group "abc"
manifest.is_public: packages are always imported private; use false or omit
manifest.solution.language: unknown C++ language "CPP99"
manifest.checker.name: must be one of standard, floats, floatsabs, floatsrel, identical, linecount, bridged
manifest.checker.precision: required integer 0..15 for floats checkers
manifest.checker.type: only "testlib" is supported
manifest.checker: bridged requires checker.cpp at package root
checker.cpp: present but manifest.checker.name is not "bridged"
manifest.tests[3].in: file not found: tests/04.in
manifest.tests[5].batch: must contain at least one test
manifest.tests[5].batch[0].points: not allowed inside a batch
manifest.tests: tests/07.in is listed more than once
manifest.tests: unreferenced test files: tests/09.in, tests/09.out
manifest.tests: total points must be greater than 0
```

Các lỗi về bố cục và kích thước giữ nguyên thông báo hiện có (`ZIP exceeds upload
limit.`, `Unsafe ZIP entry: ...`, `Missing input/output pairs: ...`,
`Expected one package root with statement.md.`, ...).

## 6. Lưu trữ trong `ProblemPackageImport.manifest`

Giữ nguyên các key v1 (`root`, `name`, `time_limit`, `memory_mb`, `statement`,
`editorial`, `source`, `tests`, `sha256`) để code hiện có tiếp tục chạy, và bổ
sung các key sau:

```json
{
  "package_version": 2,
  "package_manifest": { "...": "manifest.json sau khi validate và chuẩn hoá" },
  "origin": { "url": "https://...", "id": "456", "exported_at": "2026-11-30T09:15:00Z" },
  "cases": [
    { "type": "C", "in": "tests/01.in", "out": "tests/01.out", "points": 10, "pretest": true },
    { "type": "S", "points": 40, "pretest": false },
    { "type": "C", "in": "tests/03.in", "out": "tests/03.out" },
    { "type": "E" }
  ],
  "checker": { "name": "standard", "args": null, "file": null },
  "warnings": []
}
```

- Gói v1 có `package_version: 1` và không có `cases`; khi đó `confirm_import` giữ
  nguyên logic hiện tại.
- Với gói v2, `name`, `time_limit` và `memory_mb` chứa giá trị đã áp quy tắc ưu
  tiên, nên code điền sẵn hiện có (`ProblemCreate.post`, `get_initial`) dùng được
  ngay. `editorial` là `""` khi không có `editorial.md`.
- `tests` (danh sách cặp) vẫn được điền để `confirm_import` cũ đọc được. Khi có
  `cases`, `confirm_import` dùng `cases` để tạo dữ liệu cho `ProblemCaseFormSet`
  (thay cho `'C'`, `1`, `''` đang hard-code), ghi `ProblemData.checker` và
  `checker_args`, rồi lưu `checker.cpp` vào `custom_checker` trước khi gọi
  `ProblemDataCompiler.make_init()`.
- Các trường điền sẵn mới (`code`, `points`, `partial`, `group`, `types`,
  `source`) lấy từ `package_manifest`, chuyển `group`/`types` từ tên sang pk.

## 7. Ví dụ manifest hoàn chỉnh

```json
{
  "format": "thinkalgo-problem-package",
  "version": 2,
  "code": "tlab_daycon_max",
  "name": "Dãy con có tổng lớn nhất",
  "time_limit": 1.0,
  "memory_limit": 256,
  "points": 100,
  "partial": true,
  "group": "Uncategorized",
  "types": ["dp", "greedy"],
  "source": "ThinkAlgo Labs",
  "is_public": false,
  "solution": { "language": "CPP17" },
  "checker": { "name": "standard" },
  "tests": [
    { "in": "tests/01.in", "out": "tests/01.out", "points": 0, "pretest": true },
    { "in": "tests/02.in", "out": "tests/02.out", "points": 0, "pretest": true },
    { "batch": [
        { "in": "tests/03.in", "out": "tests/03.out" },
        { "in": "tests/04.in", "out": "tests/04.out" }
      ], "points": 40 },
    { "batch": [
        { "in": "tests/05.in", "out": "tests/05.out" },
        { "in": "tests/06.in", "out": "tests/06.out" },
        { "in": "tests/07.in", "out": "tests/07.out" }
      ], "points": 60 }
  ],
  "origin": {
    "url": "https://labs.thinkcode.vn/projects/123/problems/456",
    "id": "456",
    "exported_at": "2026-11-30T09:15:00Z"
  },
  "x_labs": { "pipeline": "compose-problem-package", "run_id": "r_01J0000000" }
}
```

ZIP tương ứng:

```
tlab_daycon_max/
  manifest.json
  statement.md
  editorial.md
  solution.cpp
  tests/01.in  tests/01.out  ...  tests/07.in  tests/07.out
```

Ví dụ checker tuỳ chỉnh (gói phải có thêm `checker.cpp` ở root):

```json
"checker": { "name": "bridged", "type": "testlib", "file": "checker.cpp" }
```

Ví dụ checker số thực:

```json
"checker": { "name": "floatsabs", "precision": 6 }
```

Manifest tối thiểu (mọi thông tin khác lấy từ statement và thư mục `tests/` như
v1; `editorial.md` thành tuỳ chọn):

```json
{ "format": "thinkalgo-problem-package", "version": 2 }
```

## 8. Ghi chú cho Labs (bên xuất gói)

- `problem.json` do `fetch-problem` sinh ra lưu `timeLimit`/`memoryLimit` dạng
  chuỗi (ví dụ `"1 giây"`, `"256 MB"`). Labs phải chuyển sang số (giây, MB) trước
  khi ghi vào manifest; không được ghi chuỗi.
- Vẫn render `statement.md` theo mẫu v1 (heading và các dòng giới hạn in đậm), bao
  gồm cả sample, với giá trị khớp manifest.
- Nên đặt tiền tố cho `code` (ví dụ `tlab_`) để giảm khả năng trùng mã. Nếu vẫn
  trùng, người duyệt sửa trên form.
- ZIP dùng đường dẫn POSIX (`/`); file văn bản dùng UTF-8 không BOM; file test
  nên dùng xuống dòng LF.
- Trước khi cho tải ZIP, Labs nên chạy cùng bộ kiểm tra cấu trúc (mục 2, 3, 5,
  phần không cần DB) để người dùng thấy lỗi sớm. `group`, `types` và
  `solution.language` chỉ được kiểm tra trên OJ.

## 9. Kiểm thử cần có (OJ)

- ZIP v1 (không có manifest) cho kết quả giống hệt hiện nay, kể cả trường hợp
  thiếu `editorial.md` vẫn báo lỗi.
- Manifest v2 tối thiểu; manifest v2 đầy đủ điền đúng mọi field, đổi memory từ MB
  sang KB đúng.
- Thứ tự ưu tiên manifest > regex > form, có cảnh báo khi giá trị lệch nhau.
- Batch, pretest và points sinh đúng chuỗi S/C/E và `init.yml` hợp lệ; tổng điểm
  bằng 0 bị từ chối lúc upload.
- `bridged` với `checker.cpp` sinh `custom_checker` và `checker_args` mà
  `make_checker` nhận được; thiếu hoặc thừa file checker bị từ chối.
- Mỗi lỗi trong mục 5, bao gồm nhiều lỗi được gom trong một thông báo,
  `is_public: true`, version lạ, key lạ, file lạ.

## 10. Ghi chú triển khai (OJ)

- Validator dùng chung: `judge/utils/problem_manifest.py` (`load_manifest`, `validate_manifest`, `statement_warnings`, `resolve_references`). Cả `utils/problem_package.py::inspect_package` và `problem_authoring/packages.py::_inspect` đều gọi validator này.
- Quy tắc từ chối file lạ (`Unsupported file`) và `editorial.md` tuỳ chọn chỉ áp dụng cho gói v2 trong luồng web; gói v1 giữ nguyên hành vi cũ.
- `create_draft` lưu thêm `manifest["resolved"] = {"group": pk, "types": [pk...], "language": pk}` sau khi kiểm tra DB.
- Nút **Import ngay** (`action=import_package`) chỉ hiện khi gói v2 có `code`, `points`, `solution.language` (đã resolve) và mọi trường bắt buộc (trừ file) của form Create đều có giá trị trong dữ liệu nút sẽ gửi (`package_form_data`). Nút này gửi đúng dữ liệu đã điền sẵn qua cùng `ProblemEditForm`, `ProposeProblemSolutionFormSet` và `confirm_import`, nên vẫn cần `judge.add_problem` và `judge.import_problem_package`; mã trùng vẫn báo trên form.
- `package_initial` chỉ ghi đè `name`, `time_limit`, `memory_limit` khi gói có giá trị (manifest hoặc regex statement). Thiếu cả hai thì giữ mặc định của form (`memory_limit` 256 MB), không ghi `None`.
- Editor authoring hợp nhất (`problem_authoring`, bật bằng `PROBLEM_AUTHORING_ENABLED`) dùng `packages.py`. Gói v2 được kiểm tra bằng cùng validator; sau **Xem trước ZIP**, người dùng chọn rõ phần cần áp:
  - **Thay đề bài**: `name`, `time_limit`, `memory_limit` (manifest > statement.md) và đề.
  - **Thay thông tin bài từ manifest.json** (`replace_metadata`): `code`, `points`, `partial`, `source`, `group`, `types` (chỉ các key có trong manifest; trang tổ chức bỏ qua `types` vì form không có trường này). `group`/`types` được resolve trong DB; tên không tồn tại báo lỗi giống mục 5.
  - **Thay bộ test**: test đơn kèm `points`/`pretest` từ `manifest.tests`, và checker nếu editor hỗ trợ.
  - **Thay mã nguồn chuẩn**: `solution.cpp`, chọn sẵn runtime theo `solution.language`.
- Giới hạn của editor (kiến trúc chỉ lưu tên checker, không lưu `checker_args` hay file checker, và chỉ có test đơn). Gói vẫn được nhận; trang xem trước hiện cảnh báo trong `warnings`, và phần đó cấu hình ở trang dữ liệu test nâng cao sau khi lưu:
  - `tests` có batch: không áp; bộ test nhập thành test đơn, mỗi test 1 điểm. Cảnh báo `manifest.tests: trình soạn chưa hỗ trợ batch; ...`.
  - checker `bridged`: không áp, dùng `standard`. Cảnh báo `manifest.checker: trình soạn chưa hỗ trợ checker "bridged"; ...`.
  - `floats`/`floatsabs`/`floatsrel` có `precision` khác 6 (mặc định của judge): không áp, dùng `standard`. Cảnh báo `manifest.checker.precision: trình soạn chỉ dùng precision mặc định 6 ...`. Với `precision` 6 thì checker được áp.
  - `standard`, `identical`, `linecount` luôn được áp.
