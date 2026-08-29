# BÁO CÁO LAB 27

## Xây dựng Workflow đánh giá Churn Risk với Human-in-the-Loop

| Thông tin | Nội dung |
|---|---|
| Học viên | **Đinh Hoàng Quân** |
| MSHV | **2A202602034** |
| Bài thực hành | Lab 27 — Human-in-the-Loop |
| Công nghệ chính | LangGraph, Streamlit, Pydantic, PostgreSQL |

---

## Tóm tắt

Bài làm xây dựng một LangGraph workflow đánh giá nguy cơ khách hàng rời bỏ
(*churn risk*), kết hợp agent reasoning, confidence routing, hard policy,
Human-in-the-Loop, giao diện phê duyệt bằng Streamlit và audit trail.

Hệ thống sử dụng Total Operating Income (TOI) và churn probability để đề xuất
hành động giữ chân khách hàng. Hành động rủi ro cao hoặc có confidence thấp bị
dừng trước khi thực thi để chờ con người **Approve**, **Reject** hoặc **Edit**.

Workflow đã hoàn thành đầy đủ artefact bắt buộc của Lab 27 và được mở rộng với:

- PostgreSQL append-only audit.
- Replay session và export CSV.
- Ba nhãn confidence: Auto, Suggest và Ask.
- A/B demonstration trên 20 trường hợp.
- Progressive-autonomy metrics.
- Bộ kiểm thử tự động gồm 12 test case.

> **Lưu ý:** Đây là hệ thống minh họa kiến trúc HITL. Agent reasoning và hành
> động thực thi đều là mô phỏng; hệ thống không thay đổi hạn mức hoặc gửi email
> thật.

## 1. Mục tiêu bài lab

Mục tiêu là xây dựng luồng xử lý:

```text
Customer Data
      ↓
Agent Reasoning
      ↓
Confidence Routing + Hard Policy
      ↓
Auto Execute hoặc Interrupt
      ↓
Human Review: Approve / Reject / Edit
      ↓
Resume Graph
      ↓
Execute / Abort
      ↓
Audit Trail
```

Kiến trúc phải bảo đảm confidence cao không được phép vượt qua policy. Ví dụ,
`increase_credit_limit` có confidence `0.99` vẫn phải được con người review.

## 2. Công nghệ sử dụng

| Thành phần | Vai trò |
|---|---|
| Python 3.10+ | Ngôn ngữ triển khai |
| LangGraph | StateGraph, routing, checkpoint và interrupt |
| Streamlit | Dashboard cho human operator |
| Pydantic | Kiểm tra schema AuditEntry |
| MemorySaver | Lưu checkpoint để pause/resume |
| PostgreSQL | Audit backend append-only |
| JSON | Audit fallback khi chưa cấu hình database |
| Docker Compose | Khởi động PostgreSQL |
| python-dotenv | Tự động đọc cấu hình `.env` |

Các thư viện nằm trong `requirements.txt`:

```text
langgraph
langchain
streamlit
pydantic
psycopg[binary]
python-dotenv
```

## 3. Cấu trúc project

```text
Day27-HITL/
├── app.py
├── graph.py
├── models.py
├── audit_store.py
├── analytics.py
├── demo.py
├── audit_log.json
├── requirements.txt
├── docker-compose.yml
├── .env.example
├── README.md
└── tests/
    └── test_workflow.py
```

## 4. Thiết kế GraphState

`GraphState` được khai báo bằng `TypedDict` và tồn tại xuyên suốt workflow.

Các trường bắt buộc:

- `customer_id`
- `proposed_action`
- `confidence_score`
- `reasoning`
- `human_decision`

Bài làm bổ sung:

| Trường | Ý nghĩa |
|---|---|
| `total_operating_income` | Total Operating Income của khách hàng |
| `churn_probability` | Xác suất khách hàng rời bỏ |
| `session_id` | Định danh audit session |
| `reviewer_id` | Người thực hiện review |
| `edited_action` | Action thay thế khi chọn Edit |
| `routing_tier` | Auto, Suggest, Ask hoặc Policy Override |
| `review_question` | Câu hỏi dành cho reviewer |
| `execution_status` | Trạng thái thực thi cuối cùng |

State được lưu bởi `MemorySaver`, vì vậy dữ liệu khách hàng không mất khi graph
bị interrupt.

## 5. Thiết kế AuditEntry

`AuditEntry` là Pydantic `BaseModel` với các trường bắt buộc:

- `timestamp`
- `agent_id`
- `action`
- `confidence`
- `reviewer_id`
- `decision`

Schema được mở rộng thêm:

- `session_id`
- `customer_id`
- `event_type`
- `payload`

Confidence được kiểm tra để luôn nằm trong khoảng `0.0–1.0`.

## 6. Agent Reasoning

Node chính:

```python
evaluate_customer(state)
```

Node nhận TOI và churn probability, sau đó trả về:

```python
{
    "proposed_action": "...",
    "confidence_score": 0.0,
    "reasoning": "...",
}
```

Logic mock hiện tại:

- Churn probability cao và TOI lớn → đề xuất `increase_credit_limit`.
- Các trường hợp còn lại → đề xuất `send_email`.
- TOI âm hoặc churn probability ngoài `0.0–1.0` bị từ chối.

Agent sử dụng logic deterministic thay cho LLM thật. Điều này giúp bài lab chạy
không cần API key và có kết quả lặp lại khi kiểm thử.

## 7. Confidence Routing và Hard Policy

Hàm routing:

```python
route_action(state)
```

| Điều kiện | Kết quả |
|---|---|
| `increase_credit_limit`, mọi confidence | Human Review |
| Low-risk action, confidence `>= 0.85` | `execute_low_risk_action` |
| Low-risk action, confidence `< 0.85` | `execute_high_risk_action` |

Hard policy được kiểm tra trước confidence threshold. Do đó:

```text
increase_credit_limit + confidence 0.99
→ execute_high_risk_action
→ Interrupt
→ Human Review
```

Để cung cấp context trên UI, escalation được gắn nhãn:

- **Auto:** confidence `>= 0.85` và action low-risk.
- **Suggest:** `0.70 <= confidence < 0.85`.
- **Ask:** confidence `< 0.70`.
- **Policy Override:** action thuộc nhóm high-risk.

Suggest và Ask đều đi đến `execute_high_risk_action`, đúng contract của bài lab.

## 8. LangGraph và Interrupt

Graph gồm các node chính:

- `evaluate_customer`
- `classify_action`
- `execute_low_risk_action`
- `execute_high_risk_action`

Graph được compile bằng:

```python
memory = MemorySaver()

graph = builder.compile(
    checkpointer=memory,
    interrupt_before=["execute_high_risk_action"],
)
```

Khi route tới `execute_high_risk_action`, graph dừng trước node đó. Streamlit
lấy pending state bằng:

```python
graph.get_state(config)
```

Sau khi reviewer quyết định:

```python
graph.update_state(config, update)
graph.invoke(None, config)
```

`config` phải sử dụng cùng `thread_id` với lần invoke ban đầu.

Node high-risk có guard bổ sung:

- Thiếu `human_decision` → không thực thi.
- Thiếu `reviewer_id` → không thực thi.
- `approve` → thực thi action gốc.
- `reject` → hủy action.
- `edit` → thực thi action đã chỉnh sửa.

## 9. Giao diện Streamlit

Ứng dụng Streamlit được chia thành ba tab.

### 9.1. Workflow

Cho phép nhập:

- Customer ID.
- Total Operating Income.
- Churn probability.

Action Card hiển thị:

- Proposed action.
- Confidence.
- Reasoning.
- Câu hỏi cụ thể cho reviewer.
- Reviewer ID.

Ba thao tác review:

1. **Approve:** thực thi action gốc.
2. **Reject:** hủy action, không thực hiện thay đổi.
3. **Edit:** chọn action thay thế và xem diff trước khi tiếp tục.

Compiled graph và `thread_id` được giữ trong `st.session_state` để không bị tạo
lại không cần thiết sau mỗi Streamlit rerun.

### 9.2. Audit & Metrics

Tab này cho phép:

- Xem backend đang sử dụng.
- Chọn và replay một session.
- Xem toàn bộ sự kiện theo trình tự.
- Export session thành CSV.
- Xem số action đã review.
- Xem approval rate.
- Xem khuyến nghị progressive autonomy.

### 9.3. A/B Experiment

Chạy so sánh deterministic trên 20 trường hợp:

| Variant | Test case | Task success | Unsafe execution | Human review |
|---|---:|---:|---:|---:|
| Full auto | 20 | 0.40 | 12 | 0 |
| HITL | 20 | 1.00 | 0 | 18 |

Đây là số liệu synthetic phục vụ minh họa, không phải kết quả nghiên cứu người
dùng thật.

## 10. Audit Trail

Hệ thống ghi các event:

1. Workflow started.
2. Agent proposal.
3. Routing.
4. Human decision.
5. Execution.

### 10.1. JSON fallback

Khi không có `DATABASE_URL`, audit được lưu vào:

```text
audit_log.json
```

File được đọc, append entry mới và ghi lại bằng cơ chế atomic replace. Lịch sử
cũ không bị thay bằng một object duy nhất.

### 10.2. PostgreSQL append-only

Khi `.env` có `DATABASE_URL`, ứng dụng sử dụng PostgreSQL. Hệ thống tự tạo:

- Bảng `audit_events`.
- Index theo `session_id`.
- Trigger `prevent_audit_event_mutation`.

Trigger từ chối mọi `UPDATE` và `DELETE`:

```text
ERROR: audit_events is append-only
```

Kiểm thử PostgreSQL thực tế đã xác nhận:

- Container ở trạng thái healthy.
- Driver `psycopg` kết nối thành công.
- Ghi và replay event thành công.
- Chuỗi workflow đầy đủ được lưu.
- Lệnh sửa audit record bị chặn.

## 11. Progressive Autonomy

Hệ thống tính:

- `reviewed_actions`
- `approved_actions`
- `approval_rate`

Chỉ khi có ít nhất 20 lượt review và approval rate lớn hơn 90%, UI mới đề xuất
xem xét mở rộng autonomy có kiểm soát.

Metric chỉ đưa ra khuyến nghị; nó không tự động bỏ hard policy.

## 12. Cài đặt và chạy hệ thống

### 12.1. Tạo môi trường Python

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 12.2. Tạo `.env`

```powershell
Copy-Item .env.example .env
```

Password PostgreSQL do người dùng tự chọn cho môi trường local. Không sử dụng
mật khẩu tài khoản thật.

```dotenv
POSTGRES_DB=hitl_audit
POSTGRES_USER=hitl
POSTGRES_PASSWORD=<YOUR_CHOSEN_LOCAL_PASSWORD>
DATABASE_URL=postgresql://hitl:<YOUR_CHOSEN_LOCAL_PASSWORD>@localhost:5432/hitl_audit
```

File `.env` đã được đưa vào `.gitignore` và không được commit lên GitHub.

### 12.3. Khởi động PostgreSQL

```powershell
docker compose up -d
docker compose ps
```

Container `postgres` phải hiển thị trạng thái `healthy`.

### 12.4. Chạy Streamlit

```powershell
streamlit run app.py
```

Địa chỉ mặc định:

```text
http://localhost:8501
```

### 12.5. Chạy LangGraph không có Streamlit

```powershell
python demo.py
```

### 12.6. Dừng hệ thống

```powershell
docker compose stop
```

Lệnh này dừng container nhưng không xóa PostgreSQL volume hoặc audit history.

## 13. Kiểm thử

Chạy toàn bộ test:

```powershell
python -m unittest discover -s tests -v
```

Các nhóm kiểm thử:

| Nhóm | Nội dung |
|---|---|
| State | Đủ field, không mất sau interrupt |
| Agent | Action, confidence và reasoning hợp lệ |
| Hard policy | High-risk luôn human review |
| Auto execute | Low-risk và confidence cao chạy tự động |
| Escalation | Confidence thấp bị interrupt |
| Resume | Approve, Reject và Edit hoạt động đúng |
| Audit | Append, replay và export hoạt động |
| Streamlit | Render đúng Action Card và các nút |
| Analytics | A/B demonstration chạy đủ 20 case |

Kết quả nghiệm thu:

```text
Ran 12 tests
OK
```

## 14. Bảo mật repository

`.gitignore` loại bỏ:

```text
.venv/
__pycache__/
.env
.streamlit/secrets.toml
.pytest_cache/
```

Repository không nên chứa:

- API key.
- Access token.
- Password thật.
- Private key.
- `.env` chứa credential.

Chỉ `.env.example` có placeholder được phép commit.

## 15. Hạn chế

- Chưa sử dụng churn model được huấn luyện từ dữ liệu thật.
- Chưa kết nối customer database hoặc core banking.
- Chưa thay đổi hạn mức tín dụng thật.
- Chưa gửi retention email thật.
- Chưa có authentication hoặc role-based access control.
- A/B result là synthetic.
- Confidence hiện là điểm mock, chưa được calibrate trên dữ liệu validation.

## 16. Hướng phát triển

- Tích hợp churn model thật và confidence calibration.
- Kiểm tra TOI từ nguồn dữ liệu đáng tin cậy.
- Thêm data-quality score trước routing.
- Bổ sung SSO, RBAC và nhiều cấp phê duyệt.
- Kết nối CRM/email với idempotency và retry.
- Thêm rollback hoặc compensation cho action thất bại.
- Theo dõi calibration drift và alert fatigue.
- Đo user trust và task success bằng nghiên cứu thực tế.

## 17. Kết luận

Bài làm đã hoàn thành mục tiêu cốt lõi của Lab 27:

- Persistent state bằng `TypedDict`.
- Audit schema bằng Pydantic.
- Agent reasoning node.
- Confidence routing kết hợp hard policy.
- `MemorySaver` và `interrupt_before`.
- Streamlit approval interface.
- Approve, Reject và Edit.
- Resume graph bằng checkpoint.
- Audit trail có khả năng truy vết.

Phần mở rộng PostgreSQL append-only, replay/export, A/B demonstration và
progressive-autonomy metrics giúp minh họa cách đưa kiến trúc HITL tiến gần hơn
đến môi trường production.

Giá trị chính của bài lab nằm ở guardrail và trách nhiệm giải trình: agent được
phép đề xuất, nhưng policy và con người giữ quyền kiểm soát cuối cùng đối với
các hành động rủi ro.

---

**Học viên:** Đinh Hoàng Quân  
**MSHV:** 2A202602034
