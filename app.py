import streamlit as st
import requests
import time
import uuid
import pandas as pd

API_URL = "http://localhost:8000"

st.set_page_config(
    page_title="AegisMind AI",
    page_icon="logo.png",
    layout="wide",
    initial_sidebar_state="expanded",
)

if "sat_token" not in st.session_state:
    st.session_state.sat_token = None
if "user_data" not in st.session_state:
    st.session_state.user_data = None
if "uploader_key" not in st.session_state:
    st.session_state.uploader_key = str(uuid.uuid4())
if "upload_job_id" not in st.session_state:
    st.session_state.upload_job_id = None
if "upload_status_msg" not in st.session_state:
    st.session_state.upload_status_msg = None
if "upload_done" not in st.session_state:
    st.session_state.upload_done = False

def get_headers():
    return {"X-Sat-Token": st.session_state.sat_token}


# ── MAIN SYSTEM STYLING (Bina f-string ke, No Double Brackets) ──
st.markdown("""
    <style>
    header[data-testid="stHeader"] {
        background-color: transparent !important;
        background-image: none !important;
        border: none !important;
        box-shadow: none !important;
        z-index: 0 !important;
    }
    .block-container { padding-top: 2rem !important; }
    .stApp, [data-testid="stAppViewContainer"], [data-testid="stSidebar"] {
        background-color: #F8FAFC !important;
    }
    [data-testid="stSidebar"] {
        border-right: 1px solid #E2E8F0 !important;
    }
    h1, h2, h3, h4, p, span, label, div {
        color: #1E293B !important;
    }
    .stButton>button {
        background-color: #FFFFFF !important;
        border: 1px solid #CBD5E1 !important;
        color: #0F172A !important;
        border-radius: 8px !important;
        transition: all 0.2s;
        font-weight: 500;
    }
    .stButton>button:hover {
        border-color: #3B82F6 !important;
        color: #3B82F6 !important;
        box-shadow: 0 4px 6px rgba(0,0,0,0.05) !important;
    }
    [data-testid="stFileUploadDropzone"] {
        background-color: #FFFFFF !important;
        border: 2px dashed #CBD5E1 !important;
        border-radius: 12px !important;
        padding: 1rem !important;
    }
    .registry-box {
        background-color: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 8px;
        padding: 12px;
        margin-bottom: 8px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.02);
    }
    .source-box {
        background: #FFFFFF;
        padding: 12px;
        border-radius: 6px;
        border: 1px solid #E2E8F0;
        border-left: 4px solid #3B82F6;
        margin-top: 8px;
        font-size: 14px;
    }
    hr { margin: 1.5rem 0 !important; border-color: #E2E8F0 !important; }
    div[data-testid="InputInstructions"] { display: none !important; }
    .telemetry-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 10px;
    }
    .telemetry-label { font-size: 13px; font-weight: 600; color: #334155; }
    .telemetry-dot-ok  { color: #10B981; margin-right: 8px; font-size: 12px; }
    .telemetry-dot-err { color: #EF4444; margin-right: 8px; font-size: 12px; }
    .telemetry-badge {
        font-size: 11px;
        font-weight: 700;
        color: #475569;
        background-color: #F1F5F9;
        padding: 4px 8px;
        border-radius: 6px;
        border: 1px solid #E2E8F0;
    }
    .login-wrapper {
        display: flex;
        justify-content: center;
        align-items: center;
        min-height: 80vh;
    }
    /
    div[data-testid="stDataFrameToolbar"] {
        display: none !important;
    }
    </style>
""", unsafe_allow_html=True)


# ==========================================
# LOGIN SCREEN
# ==========================================
if not st.session_state.sat_token:

    # WOHI APNA SUTRA: Jab tak token nahi hai, sidebar layout ko DOM paint level par block rakho
    st.markdown("""
        <style>
        [data-testid="stSidebar"] {
            display: none !important;
        }
        </style>
    """, unsafe_allow_html=True)

    spacer_left, col_center, spacer_right = st.columns([1, 2.5, 1])

    with col_center:
        st.markdown("<br><br><br>", unsafe_allow_html=True)

        with st.form("auth_gateway", border=True):
            st.markdown("### ⌘ AegisMind Auth Gateway")
            st.markdown("##### Advanced Cognitive RAG & Vision Core")
            st.caption("Identity verification required. Input your SAT to authenticate access.")
            st.markdown("<br>", unsafe_allow_html=True)

            token_input = st.text_input(
                "SAT",
                type="password",
                placeholder="Enter your Secure Access Token",
                label_visibility="collapsed",
            )

            submitted = st.form_submit_button("Authenticate Access", use_container_width=True)

            if submitted:
                if not token_input.strip():
                    st.warning("SAT required for authentication.")
                else:
                    with st.spinner("Verifying User..."):
                        try:
                            res = requests.get(
                                f"{API_URL}/me",
                                headers={"X-Sat-Token": token_input.strip()},
                                timeout=8,
                            )
                            if res.status_code == 200:
                                st.session_state.sat_token = token_input.strip()
                                st.session_state.user_data = res.json()
                                st.rerun()
                            else:
                                st.error("Access Denied. Invalid or expired SAT token.")
                        except requests.exceptions.ConnectionError:
                            st.error("Cannot reach the backend. Make sure the server is running on port 8000.")
                        except Exception as e:
                            st.error(f"Unexpected error: {e}")

    # Pure block detach via hard stop
    st.stop()


# ==========================================
# AUTHENTICATED ZONE
# ==========================================
user = st.session_state.user_data
role = user.get("role", "employee")

display_name = "Admin" if role == "admin" else user.get("name", "Employee")
display_role = "ADMIN" if role == "admin" else "EMPLOYEE"

st.sidebar.title("⌘  AegisMind AI")
st.sidebar.caption(f"Logged in as: **{display_name}**")
st.sidebar.caption(f"Role: **{display_role}** | ID: {user.get('emp_id', '')}")
st.sidebar.markdown("<hr>", unsafe_allow_html=True)

if role == "admin":
    nav_opts = ["✦ Query Engine", "⑆ HR Panel", "▦ Data Registry", "⌸ Audit Logs", "⌬ Architecture"]
else:
    nav_opts = ["✦ Query Engine", "⌬ Architecture"]

nav_choice = st.sidebar.radio("Navigation", nav_opts, label_visibility="collapsed")

st.sidebar.markdown("<hr>", unsafe_allow_html=True)

# PURANA WAFAADAR LOGOUT: Sirf state clear aur simple clean rerun (No glitch params)
if st.sidebar.button("⏻ 𝗟𝗼𝗴𝗼𝘂𝘁", use_container_width=True):
    for key in list(st.session_state.keys()):
        del st.session_state[key]
    st.rerun()

st.sidebar.markdown("<br><br>", unsafe_allow_html=True)
st.sidebar.markdown("### System Telemetry")

try:
    health_res = requests.get(f"{API_URL}/health", timeout=5)
    if health_res.status_code == 200:
        engines_data = health_res.json().get("engines", {})
        offline_terms = {"error", "none", "offline", "failed"}
        for component, status in engines_data.items():
            status_str  = str(status).lower()
            is_error    = any(t in status_str for t in offline_terms)
            dot_class   = "telemetry-dot-err" if is_error else "telemetry-dot-ok"
            clean_badge = str(status).split("(")[0].strip()
            if len(clean_badge) > 22:
                clean_badge = clean_badge[:22] + "..."
            st.sidebar.markdown(f"""
                <div class="telemetry-row">
                    <div><span class="{dot_class}">●</span><span class="telemetry-label">{component}</span></div>
                    <span class="telemetry-badge">{clean_badge}</span>
                </div>
            """, unsafe_allow_html=True)
    else:
        st.sidebar.warning("Telemetry unavailable.")
except Exception:
    st.sidebar.error("Backend offline.")

if nav_choice != "⌬ Architecture":
    st.markdown(f"## Welcome {display_name}")
    st.markdown("<hr style='margin-top: 0px;'>", unsafe_allow_html=True)


# ==========================================
# VIEW 1: QUERY ENGINE
# ==========================================
if nav_choice == "✦ Query Engine":
    st.title("✦ Query Engine")

    doc_options = {"Global Search (All Allowed Data)": ""}
    try:
        docs_res = requests.get(f"{API_URL}/documents", headers=get_headers(), timeout=10)
        if docs_res.status_code == 200:
            for d in docs_res.json().get("documents", []):
                doc_options[d["filename"]] = d["document_id"]
    except Exception:
        st.warning("Could not fetch document list. Backend may be slow.")

    st.markdown("**Note:** Selecting a specific document restricts the search scope strictly to this file's context.")
    selected_filename = st.selectbox("Target Document (Optional)", list(doc_options.keys()), key="qe_doc_select")
    query_text = st.text_area("Enter your query", height=120, key="qe_query_text")

    if st.button("Execute Query", key="qe_submit"):
        if not query_text.strip():
            st.warning("Query cannot be empty.")
        else:
            payload = {"question": query_text.strip(), "doc_id": doc_options[selected_filename]}
            with st.spinner("Routing query → Retrieving context → Reranking → Generating answer..."):
                try:
                    res = requests.post(
                        f"{API_URL}/query",
                        json=payload,
                        headers=get_headers(),
                        timeout=(10, 300),
                    )
                    if res.status_code == 200:
                        data = res.json()

                        st.markdown("### Response")
                        st.info(data.get("answer", "No answer returned."))

                        conf = data.get("confidence", {})
                        conf_label = conf.get("label", "unknown").upper()
                        conf_score = conf.get("score", 0.0)
                        conf_color = {"HIGH": "#10B981", "MEDIUM": "#F59E0B", "LOW": "#EF4444"}.get(conf_label, "#94A3B8")
                        st.markdown(
                            f"<span style='font-size:13px; color:{conf_color}; font-weight:700;'>"
                            f"AI Confidence: {conf_label} ({conf_score:.2f})</span> — {conf.get('note','')}",
                            unsafe_allow_html=True,
                        )

                        sources = data.get("sources", [])
                        if sources:
                            st.markdown("#### Sourced From:")
                            for s in sources:
                                st.markdown(f"""
                                <div class='source-box'>
                                    <b>{s['filename']}</b> &nbsp;·&nbsp; Pages: {s['pages']}<br>
                                    <span style='color:#64748B; font-size:12px;'>
                                        Type: {s['source_type'].upper()} &nbsp;|&nbsp;
                                        Sensitivity: {s['sensitivity'].upper()} &nbsp;|&nbsp;
                                        Chunks: {', '.join(s.get('chunk_refs', [])[:3])}{'...' if len(s.get('chunk_refs',[])) > 3 else ''}
                                    </span>
                                </div>
                                """, unsafe_allow_html=True)

                        if role == "admin":
                            trace = data.get("retrieval_trace", {})
                            with st.expander("Retrieval Trace (Admin Debug)"):
                                st.json(trace)

                    elif res.status_code == 403:
                        st.error(f"Access Denied: {res.json().get('detail', 'You do not have permission.')}")
                    else:
                        st.error(f"Engine Error ({res.status_code}): {res.json().get('detail', res.text)}")

                except requests.exceptions.Timeout:
                    st.error("Request timed out. The LLM may be under load — try again.")
                except Exception as e:
                    st.error(f"Connection error: {e}")


# ==========================================
# VIEW 2: HR PANEL (Admin Only)
# ==========================================
elif nav_choice == "⑆ HR Panel":
    st.title("👥 Employee Management")

    with st.expander("➕ Onboard New Employee", expanded=True):
        with st.form(key="onboard_form", clear_on_submit=True):
            # Added Job Title
            c1, c2, c3 = st.columns(3)
            emp_id = c1.text_input("Employee ID*", value="EMP-", max_chars=7, key="hr_emp_id")
            dept   = c2.text_input("Department*", key="hr_dept")
            job_title = c3.text_input("Job Title*", key="hr_title", placeholder="e.g. AI Engineer")
            
            c4, c5, c6 = st.columns(3)
            fname = c4.text_input("First Name*", key="hr_fname")
            mname = c5.text_input("Middle Name", key="hr_mname", help="Optional")
            lname = c6.text_input("Last Name*",  key="hr_lname")

            c7, c8 = st.columns(2)
            email_prefix = c7.text_input("Corporate Email Prefix*", help="Domain @aegismindai.com will be added automatically")
            mgr = c8.text_input("Reporting Manager*", key="hr_mgr")

            submit_btn = st.form_submit_button("Generate Secure Token")

            if submit_btn:
                import re
                
                # Validation updated for new fields
                if not all([emp_id.strip(), fname.strip(), lname.strip(), dept.strip(), job_title.strip(), email_prefix.strip(), mgr.strip()]):
                    st.warning("All mandatory fields (*) are required.")
                elif not re.match(r"^EMP-\d{3}$", emp_id.strip()):
                    st.error("⚠️ Invalid Employee ID! Must be 'EMP-' followed by 3 digits (e.g., EMP-234).")
                else:
                    full_first_name = f"{fname.strip()} {mname.strip()}".strip()
                    # Email creation logic
                    corporate_email = f"{email_prefix.strip().replace(' ', '.').lower()}@aegismindai.com"
                    
                    payload = {
                        "emp_id":            emp_id.strip(),
                        "first_name":        full_first_name,
                        "last_name":         lname.strip(),
                        "department":        dept.strip(),
                        "job_title":         job_title.strip(), # New
                        "email":             corporate_email,   # New
                        "reporting_manager": mgr.strip(),
                        "role":              "employee"
                    }
                    res = requests.post(f"{API_URL}/users/create", json=payload, headers=get_headers())
                    if res.status_code == 200:
                        data = res.json()
                        st.success(data["message"])
                        st.code(data["sat_token"], language="text")
                        st.caption("Copy this SAT Token now. It is the employee's only login credential and cannot be recovered.")
                    else:
                        st.error(res.json().get("detail", "Failed to create user."))
    
    # ---------------- FETCH DATA FIRST ----------------
    users_list = []
    try:
        users_res = requests.get(f"{API_URL}/users/list", headers=get_headers(), timeout=10)
        if users_res.status_code == 200:
            users_list = users_res.json().get("employees", [])
    except Exception as e:
        st.error(f"Could not fetch users: {e}")

    # ---------------- DANGER ZONE (NOW IN MIDDLE) ----------------
    revoke_mapping = {}
    for u in users_list:
        if u.get("role", "").lower() != "admin": # Don't delete admin
            # Smart String: EMP-ID - Name - Department
            display_str = f"{u['emp_id']} - {u['name']} - {u['department']}"
            revoke_mapping[display_str] = u['emp_id']

    if revoke_mapping:
        st.markdown("---")
        with st.expander("User Decommissioning Protocol", expanded=False):
            st.error("**WARNING**: This will permanently delete the employee from the database. To just manage file access, go to the Data Registry.")
            
            # Selectbox uses the smart string keys
            selected_display = st.selectbox("Select Employee to Remove:", ["-- Select Employee --"] + list(revoke_mapping.keys()))
            
            if st.button("🗑️ Delete Employee Permanently", type="primary"):
                if selected_display == "-- Select Employee --":
                    st.error("Please select a valid Employee first.")
                else:
                    emp_to_delete = revoke_mapping[selected_display] # Fetch actual ID from mapping
                    try:
                        del_res = requests.delete(f"{API_URL}/users/delete/{emp_to_delete}", headers=get_headers())
                        if del_res.status_code == 200:
                            st.success(f"✅ Employee {emp_to_delete} sucessfully removed permanently from DB!")
                            time.sleep(1) # Rerun se pehle thoda wait taaki success message dikhe
                            st.rerun() 
                        else:
                            st.error(f"Failed to remove employee: {del_res.json().get('detail', 'Unknown error')}")
                    except Exception as e:
                        st.error(f"Error connecting to backend: {e}")
                        

    # ---------------- ACTIVE DIRECTORY TABLE (NOW AT BOTTOM) ----------------
    st.markdown("---")
    st.markdown("### Active Directory")
    if users_list:
        df = pd.DataFrame(users_list)
        cols_to_show = ["emp_id", "name", "email", "job_title", "department", "reporting_manager", "role", "sat_token"]
        # Safe filtering in case old users don't have email/title
        available_cols = [c for c in cols_to_show if c in df.columns]
        
        df = df[available_cols]
        df.columns = [c.replace('_', ' ').title() for c in available_cols]
        
        st.dataframe(df, use_container_width=True, hide_index=True)
    else:
        st.info("No employees found. Create one above.")

# ==========================================
# VIEW 3: SECURE VAULT (Admin Only)
# ==========================================
elif nav_choice == "▦ Data Registry":
    st.title("📤 Vector Corpus & Security Matrix")

    try:
        users_res = requests.get(f"{API_URL}/users/list", headers=get_headers(), timeout=10)
        emp_dict  = {}
        if users_res.status_code == 200:
            for u in users_res.json().get("employees", []):
                if u["role"] != "admin":
                    emp_dict[f"{u['name']} ({u['emp_id']})"] = u["sat_token"]
    except Exception:
        emp_dict = {}
        st.warning("Could not fetch employee list for ACL assignment.")

    st.subheader("Data Ingestion")

    with st.form("upload_form", clear_on_submit=True):
        uploaded_file = st.file_uploader(
            "Upload Payload",
            type=["pdf", "docx", "csv", "json"],
            key=st.session_state.uploader_key,
            label_visibility="collapsed",
        )
        c1, c2 = st.columns(2)
        src_type = c1.selectbox("Data Type",        ["document", "csv", "json_log", "audit", "report"], key="vault_srctype")
        sens     = c2.selectbox("Sensitivity Level", ["general", "confidential", "restricted"],          key="vault_sens")

        st.markdown("**Grant Access To (ACL):**")
        selected_emps = st.multiselect(
            "Select Employees (leave blank = Admin-only document)",
            list(emp_dict.keys()),
            key="vault_emps",
        )

        form_submitted = st.form_submit_button("Encrypt & Process Payload")

    if form_submitted:
        if uploaded_file is None:
            st.warning("Please attach a file before submitting.")
        else:
            allowed_sats = ",".join([emp_dict[e] for e in selected_emps])
            files        = {"file": (uploaded_file.name, uploaded_file.getvalue(), uploaded_file.type)}
            data_fields  = {"source_type": src_type, "sensitivity": sens, "allowed_employee_sats": allowed_sats}

            try:
                res = requests.post(
                    f"{API_URL}/upload",
                    files=files,
                    data=data_fields,
                    headers=get_headers(),
                    timeout=(10, 120),
                )
                if res.status_code == 200:
                    st.session_state.upload_job_id    = res.json().get("job_id")
                    st.session_state.upload_done      = False
                    st.session_state.upload_status_msg = "File submitted. Checking status..."
                    st.session_state.uploader_key     = str(uuid.uuid4())
                    st.rerun()
                else:
                    st.error(res.json().get("detail", "Upload request failed."))
            except Exception as e:
                st.error(f"Upload failed: {e}")

    if st.session_state.get("upload_job_id") and not st.session_state.get("upload_done"):
        try:
            status_res = requests.get(
                f"{API_URL}/upload/status/{st.session_state.upload_job_id}",
                headers=get_headers(),
                timeout=10,
            )
            if status_res.status_code == 200:
                s_data = status_res.json()
                status = s_data.get("status")
                msg    = s_data.get("message", "")

                if status == "done":
                    st.success(msg)
                    st.session_state.upload_done      = True
                    st.session_state.upload_job_id    = None
                    st.session_state.upload_status_msg = None
                elif status == "failed":
                    st.error(msg)
                    st.session_state.upload_done   = True
                    st.session_state.upload_job_id = None
                else:
                    st.info(f"Processing: {msg}")
                    time.sleep(2)
                    st.rerun()
        except Exception as e:
            st.warning(f"Could not check job status: {e}")

    st.markdown("<hr>", unsafe_allow_html=True)

    col_left, col_right = st.columns([8, 2])
    col_left.subheader("Vector DB Registry")
    if col_right.button("Purge Semantic Cache", key="purge_cache"):
        try:
            requests.delete(f"{API_URL}/cache", headers=get_headers(), timeout=10)
            st.success("Semantic cache cleared.")
        except Exception as e:
            st.error(f"Cache clear failed: {e}")

    try:
        docs_res = requests.get(f"{API_URL}/documents", headers=get_headers(), timeout=10)
        if docs_res.status_code == 200:
            docs_list = docs_res.json().get("documents", [])
            if not docs_list:
                st.info("No documents indexed yet.")
            for d in docs_list:
                st.markdown("<div class='registry-box'>", unsafe_allow_html=True)
                c1, c2, c3 = st.columns([5, 3, 1])
                c1.markdown(
                    f"**{d['filename']}**<br>"
                    f"<span style='font-size:12px; color:#64748B;'>"
                    f"Type: {d['source_type'].upper()} &nbsp;·&nbsp; {d['chunks']} Chunks"
                    f"</span>",
                    unsafe_allow_html=True,
                )
                c2.markdown(
                    f"<span class='telemetry-badge'>{d['sensitivity'].upper()}</span>",
                    unsafe_allow_html=True,
                )
                if c3.button("Drop", key=f"del_{d['document_id']}", use_container_width=True):
                    try:
                        requests.delete(f"{API_URL}/documents/{d['document_id']}", headers=get_headers(), timeout=10)
                        st.rerun()
                    except Exception as e:
                        st.error(f"Delete failed: {e}")
                
                # --- NAYA DOC-LEVEL ACCESS CONTROL BLOCK ---
                with st.expander("🛡️ Manage File Access"):
                    # Existing allowed SATs extract karna
                    current_sats = [s.strip() for s in d.get("allowed_sats", "").split(",") if s.strip()]
                    
                    # SATs ko wapas Employee Names me map karna UI ke liye
                    current_emp_names = []
                    for name_id, sat in emp_dict.items():
                        if sat in current_sats:
                            current_emp_names.append(name_id)
                    
                    # Multiselect for editing
                    new_selected = st.multiselect(
                        "Authorized Employees",
                        list(emp_dict.keys()),
                        default=current_emp_names,
                        key=f"acl_edit_{d['document_id']}"
                    )
                    
                    if st.button("Update Access", key=f"btn_acl_{d['document_id']}"):
                        # Naye selected employees ke SATs wapas comma me join karo
                        new_sats_string = ",".join([emp_dict[e] for e in new_selected])
                        
                        res = requests.patch(
                            f"{API_URL}/documents/{d['document_id']}/access",
                            data={"allowed_employee_sats": new_sats_string},
                            headers=get_headers()
                        )
                        if res.status_code == 200:
                            st.success("✅ File access updated!")
                            time.sleep(1)
                            st.rerun()
                        else:
                            st.error("Failed to update access.")
                            
                st.markdown("</div>", unsafe_allow_html=True)
    except Exception as e:
        st.error(f"Could not load document registry: {e}")


# ==========================================
# VIEW 4: AUDIT LOGS (Admin Only)
# ==========================================
elif nav_choice == "⌸ Audit Logs":
    st.title("🛡️ Global Query Telemetry & Audit Trail")
    st.caption("Live feed of all enterprise queries, accessed sources, and security blocks.")

    col_a, col_b = st.columns([10, 2])
    limit = col_a.slider("Records to fetch", min_value=10, max_value=500, value=100, step=10, key="audit_limit")
    if col_b.button("Refresh Feed", key="audit_refresh"):
        st.rerun()

    try:
        res = requests.get(
            f"{API_URL}/audit",
            params={"limit": limit},
            headers=get_headers(),
            timeout=10,
        )
        if res.status_code == 200:
            logs = res.json().get("audit_log", [])
            if logs:
                df = pd.DataFrame(logs)[[
                    "timestamp", "emp_id", "employee_name", "department",
                    "role", "question", "access_denied"
                ]]
                df.columns = ["Timestamp", "Emp ID", "Name", "Department", "Role", "Query", "Blocked"]

                def highlight_blocked(val):
                    return "color: #EF4444; font-weight: bold" if val else ""

                st.dataframe(
                    df.style.map(highlight_blocked, subset=["Blocked"]),
                    use_container_width=True,
                    hide_index=True,
                )

                blocked_count = df["Blocked"].sum()
                total         = len(df)
                st.caption(f"Showing {total} records · {int(blocked_count)} access-denied events")
            else:
                st.info("No queries logged yet. Activity will appear here once employees start using the system.")
        elif res.status_code == 403:
            st.error("Access Denied. Only the Super Admin can view audit logs.")
        else:
            st.error(f"Failed to load audit log: {res.status_code}")
    except Exception as e:
        st.error(f"Connection error: {e}")


# ==========================================
# VIEW 5: ARCHITECTURE
# ==========================================
elif nav_choice == "⌬ Architecture":
    st.title("⌬ System Architecture")
    st.markdown("### Enterprise RAG Intelligence Pipeline")
    st.caption(
        "A production-grade, secure, context-aware RAG pipeline engineered for "
        "large-scale enterprise data silos, hardware-optimized local generation, and strict per-employee access control."
    )
    st.markdown("---")

    st.markdown("#### 1. Dual-Role Identity & Lifecycle Management")
    st.markdown(
        "The system enforces a strict two-role RBAC framework authenticated via a passwordless Secure Access Token (SAT).\n"
        "* **Super Admin:** Holds exclusive privileges for employee onboarding (enforcing strict `EMP-\\d{3}` regex validation, "
        "automatic corporate `@aegismindai.com` email provisioning), document ingestion, dynamic ACL assignment, "
        "semantic cache purging, and viewing central audit logs.\n"
        "* **Employee:** Restricted access model. Users can only execute queries against files explicitly shared with them "
        "via the Document-Centric ACL, backed by a professional User Decommissioning Protocol (Offboarding) that instantly revokes all system tokens."
    )

    st.markdown("#### 2. Multi-Silo Data Ingestion & Auto-Versioning")
    st.markdown(
        "Accepts multi-format payloads including PDF, DOCX, CSV, and JSON, parsing them into granular structured page chunks. "
        "To prevent cross-silo data contamination, embeddings are stored in five isolated ChromaDB vector collections "
        "(`pdf_docs`, `docx_docs`, `csv_data`, `json_logs`, `reports`). Every file undergoes SHA-256 deduplication and "
        "Jaccard similarity analysis against existing registries to enable automatic version updates and in-place replacements."
    )

    st.markdown("#### 3. Dual-Mode Search & Intelligent Query Routing")
    st.markdown(
        "The retrieval engine operates in two highly optimized modes:\n"
        "* **Targeted Document Search:** Users can isolate their query scope to a single specific file using the UI dropdown, "
        "forcing ChromaDB to filter vectors strictly by that `doc_id` and skipping all other documents.\n"
        "* **Global Intelligent Routing:** If searching globally, natural language queries are parsed for intent keywords. "
        "Queries with system terms (e.g., 'error', 'incident') automatically route to JSON logs; structural terms (e.g., 'table', 'dataset') "
        "route to CSV data, drastically lowering latency and eliminating irrelevant chunk pollution."
    )

    st.markdown("#### 4. Pre-Auth Secured Semantic Cache (FAISS)")
    st.markdown(
        "Repeated or semantically close queries (L2 distance < 0.15) are intercept-served directly via a local FAISS index to eliminate LLM load. "
        "Crucially, **Security takes precedence over performance:** Before any cached answer is rendered, the system intercepts the process to "
        "re-verify the employee's live database status and cross-check their SAT token permissions against every single source document embedded "
        "inside that cached response."
    )

    st.markdown("#### 5. Reranking, Generation & Explainability")
    st.markdown(
        "Raw chunks retrieved from vector stores are passed through FlashRank for high-precision cross-attention reranking. "
        "The top-scoring passages are context-expanded to their original parent-page windows and fed into the local Phi-3.5 engine (via Ollama). "
        "The output is synthesized into clear professional prose, accompanied by rich explainability telemetry: exact page mapping, "
        "source filenames, chunk references, a mathematical confidence label, and an admin retrieval trace."
    )

    st.markdown("#### 6. Live Compliance Auditing & Guardrails")
    st.markdown(
        "Every single user interaction is permanently logged into an un-editable SQLite `query_audit` table. "
        "The system captures complete query metadata: Timestamp, Employee ID, Name, Department, Role, the exact Question text, "
        "and an Answer summary. It enforces hard guardrails, automatically intercepting sensitive keywords (e.g., salary, layoffs) "
        "for non-admin users, blocking the execution and flagging the audit record with an explicit `access_denied` marker."
    )

    st.markdown("#### 7. Hardware-Aware Concurrency Control")
    st.markdown(
        "To avoid thread thrashing, hybrid CPU core performance bottlenecks, and kernel crashes during local inference, "
        "the execution environment is governed by the `AEGISMIND_THREADS` environment variable. It locks local model generation "
        "to a safe fallback of 4 threads, guaranteeing low-latency responses while preserving hosting system stability during deployment."
    )