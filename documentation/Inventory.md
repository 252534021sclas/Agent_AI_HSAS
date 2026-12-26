# HSAS restoration inventory

The original reference is HSAS-before-upgrade.zip. The working version immediately before restoration is HSAS-before-restoration.zip. Changes include decorators and role checks. Source comparison does not imply individual test execution.

## Python functions and agents

### app.py

- Changed during upgrade — _ensure_report_access, _normalize_report_payload, add_bed_api, add_inventory, admin_users_api, allocate_bed_api, approve_inventory, chat_patient, create_appointment_api, create_doctor_account, create_inventory_item, create_lab_account, delete_appointment, delete_inventory_item, discharge_patient_api, doctor_update_appointment_status_api, get_appointments, get_beds, get_doctors, get_inventory, inventory_alerts_api, inventory_audit_logs_api, inventory_demand_prediction_api, inventory_expiry_alerts_api, inventory_locations_api, inventory_page, inventory_prescription_check_api, inventory_prescription_issue_api, inventory_reorder_create_api, inventory_reorders_api, inventory_stats, inventory_supplier_summary_api, inventory_transfer_api, inventory_usage_analytics_api, lab_critical_alerts_api, login, logout, patient_flow_alerts_api, patient_flow_analytics_api, patient_flow_call_next_api, patient_flow_dashboard_api, patient_flow_entries_api, patient_flow_page, patient_flow_queue_api, patient_flow_register_api, patient_flow_stats, patient_flow_timeline_api, patient_flow_transition_api, predict_inventory, reschedule_appointment_api, signup, update_inventory, update_inventory_stock, update_last_active, ward_summary
- Changed during restoration — chat_patient, prescription_text, remember_patient_workflow, upload_report_api
- Missing original functions — None

### agents/appointment_agent.py

Original functions

_get_patient_by_user, _get_doctor_by_user, _is_past_slot, _validate_appointment_datetime, get_all_appointments, get_appointment_stats, find_available_slots, create_appointment, reschedule_appointment, get_doctors_list

- Changed during upgrade — create_appointment, reschedule_appointment
- Changed during restoration — None
- Missing original functions — None

### agents/chat_agent.py

Original functions

process_chat_message

- Changed during upgrade — None
- Changed during restoration — None
- Missing original functions — None

### agents/diagnostic_agent.py

Original functions

_map_request_to_legacy, get_all_lab_tests, get_diagnostic_stats, add_lab_test, upload_test_report, update_test_status, generate_report, get_pending_tests, get_critical_results

- Changed during upgrade — None
- Changed during restoration — None
- Missing original functions — None

### agents/inventory_agent.py

Original functions

_today, _now, _to_date, _status, _log, get_all_inventory, get_inventory_stats, get_expiry_alerts, _ensure_location, _maybe_reorder, predict_stock_needs, approve_restock, add_inventory_item, update_stock_level, get_supplier_summary, get_usage_analytics, predict_inventory_demand, get_location_stock, create_stock_transfer, create_reorder_request, get_reorder_requests, consume_medicine, check_stock_for_medicine, issue_medicine_from_prescription, get_inventory_transactions, get_inventory_overview, handle_inventory_chat_command

- Changed during upgrade — predict_stock_needs
- Changed during restoration — None
- Missing original functions — None

### agents/patient_features.py

Original functions

normalize_department_text, _selected_family_member, get_active_patient_context, create_notification, analyze_symptoms, get_notifications, mark_notification_read, mark_all_notifications_read, get_patient_summary, build_recommendations, get_family_members, add_family_member, update_family_member, get_predictive_alerts, trigger_emergency_event, get_chat_state, set_chat_state, detect_intent_agent, parse_family_target, normalize_slot_datetime, parse_datetime_preferences, _part_of_day_match, _map_symptom_to_department, get_available_slots_for_doctor, validate_slot_is_available, reserve_or_book_slot, _build_slot_objects, get_available_doctors_for_datetime, match_selected_slot

- Changed during upgrade — None
- Changed during restoration — None
- Missing original functions — None

### agents/patient_flow_agent.py

Original functions

_now, _today, _ensure_schema, _ensure_runtime_ready, _next_token, _ensure_seed_data, _route_department, _is_emergency, _queue_type, _next_queue_number, _create_alert, _load_entry_by_token, _record_transition, register_patient_entry, transition_patient_stage, call_next_patient, get_flow_entries, get_department_queue, get_flow_alerts, get_flow_timeline, get_patient_flow_stats, get_all_beds, get_beds_by_ward, get_ward_summary, allocate_bed_ai, allocate_bed, discharge_patient, get_available_beds, suggest_bed_allocation, find_patient_flow, get_waiting_over_threshold, get_patient_flow_dashboard, get_patient_flow_analytics, handle_patient_flow_chat_command

- Changed during upgrade — allocate_bed
- Changed during restoration — None
- Missing original functions — None

### agents/role_chatbot.py

Original functions

process_role_chat_message

- Changed during upgrade — None
- Changed during restoration — None
- Missing original functions — None

### services/admin_service.py

- Changed during upgrade — update_user_role
- Changed during restoration — None
- Missing original functions — None

### services/chat_history_service.py

- Changed during upgrade — save_role_chat_message
- Changed during restoration — None
- Missing original functions — None

### services/chatbot_engine.py

- Changed during upgrade — _handle_admin
- Changed during restoration — _format_datetime_readable, _handle_diagnostic, _handle_patient_flow, format_date_readable
- Missing original functions — None

### services/lab_service.py

- Changed during upgrade — None
- Changed during restoration — enter_lab_result
- Missing original functions — None

### services/pdf_service.py

- Changed during upgrade — _safe_filename
- Changed during restoration — _format_date_display, _normalize_multiline
- Missing original functions — None

- Added during upgrade — services/platform_access.py
### services/report_service.py

- Changed during upgrade — get_patient_reports, get_report_by_id
- Changed during restoration — None
- Missing original functions — None

### utils/email_sender.py

- Changed during upgrade — send_email, send_notification_email
- Changed during restoration — None
- Missing original functions — None

## Browser components

The root Jinja templates used inline CSS and JavaScript, Tailwind CDN and page-specific libraries. No standalone stylesheet was in the original active static folder. Both original scripts, role_chat_widget.js and patient_dashboard_fix.js, remain. The older backend and frontend copies are untouched.

### admin.html

Admin Dashboard - MediCore AI

- Script sources — https://cdn.tailwindcss.com, https://cdn.jsdelivr.net/npm/chart.js, {{ url_for('static', filename='role_chat_widget.js') }}
- Page functions — loadDashboard, approveStock, openDoctorCreateModal, closeDoctorModal, openLabCreateModal, closeLabModal, loadOnlineDoctors, openBedModal, closeBedModal, logout, loadAdminNotifications, loadManagementTables, loadAdminAnalytics, loadUsers, toggleUser, updateUserRole, loadDepartments, loadAdminAppointments, updateAppointmentStatus

### appointment.html

Appointment Management - MediCore AI

- Script sources — https://cdn.tailwindcss.com, {{ url_for('static', filename='role_chat_widget.js') }}
- Page functions — logout, openNewAppointmentModal, closeNewAppointmentModal, loadDoctors, cancelAppointment, loadAppointments, sendChatMessage

### dashboard.html

Patient Dashboard - MediCore

- Script sources — https://cdn.tailwindcss.com, {{ url_for('static', filename='role_chat_widget.js') }}, {{ url_for('static', filename='patient_dashboard_fix.js') }}
- Page functions — api, esc, setMsg, openChatPanel, addBubble, botBlock, sendPatientMessage, mkBtn, card, renderQuickRow, showTyping, hideTyping, renderChips, renderSimple, renderChatTable, renderPayload, sendChat, initWelcome, loadChatHistory, loadProfile, loadDepartments, loadDoctors, loadSlots, loadSummary, loadAppointments, loadReports, loadBedAvailability, findDoctors, cancelAppointment, rescheduleAppointment, loadRecords, loadPrescriptions, loadNotifications, markNotificationRead, markAllNotificationsRead, loadFamilyMembers, selectFamilyMember, refreshAll, init

### diagnostic.html

Diagnostics & Lab Reports - MediCore AI

- Script sources — https://cdn.tailwindcss.com, {{ url_for('static', filename='role_chat_widget.js') }}
- Page functions — logout, loadDiagnostics, viewReport, closeReportModal, sendChatMessage

### doctor.html

Doctor Dashboard - MediCore

- Script sources — https://cdn.tailwindcss.com, {{ url_for('static', filename='role_chat_widget.js') }}
- Page functions — setConsultationMessage, setLabReqMessage, loadDoctorProfile, loadDoctorAnalytics, loadDoctorAvailability, loadDoctorPrescriptions, loadDoctorEmergencies, loadAppointments, loadPatients, loadLabTests, loadDoctorLabReadiness, loadDoctorNotifications, renderDoctorLabTable, showPatientDetail, quickComplete, addChatMessage, addChatTable, sendChat, init

### index.html

MediCore AI - Intelligent Hospital Resource Management

- Script sources — https://cdn.tailwindcss.com
- Page functions — inline handlers

### inventory.html

Inventory Management - MediCore AI

- Script sources — https://cdn.tailwindcss.com, {{ url_for('static', filename='role_chat_widget.js') }}
- Page functions — logout, openAddItemModal, closeAddItemModal, deleteItem, updateStock, loadInventory, createReorder, approveReorder, loadAdvancedPanels, checkUserRole, applyRoleRestrictions, sendChatMessage

### lab.html

Lab Dashboard - MediCore

- Script sources — https://cdn.tailwindcss.com
- Page functions — badge, setText, api, renderFilters, renderSummary, parseResultsToJson, formatTime, renderQueue, loadNotifications, loadCriticalAlerts, loadPerformance, loadQueue, loadSummary, loadAll, updateStatus, reopenReport, generateInsights, loadHistory, openResultModal, closeResultModal, saveResults, setFilter, esc, mkBtn, normalizeQuickItem, renderQuickRow, addBubble, card, botBlock, renderChatTable, renderPayload, showTyping, hideTyping, loadRoleChatHistory, sendChat

### login.html

Login - MediCore AI

- Script sources — https://cdn.tailwindcss.com
- Page functions — selectRole

### patient_flow.html

Patient Flow & Bed Management - MediCore AI

- Script sources — https://cdn.tailwindcss.com, {{ url_for('static', filename='role_chat_widget.js') }}
- Page functions — logout, pfApi, stageBadge, loadPatientFlow, quickMove, sendChatMessage

### signup.html

Sign Up - MediCore AI

- Script sources — https://cdn.tailwindcss.com
- Page functions — selectRole

## Original Flask routes

| Methods | Path | Handler | Retained |
|---|---|---|---|
| GET | / | landing | Yes |
| GET,POST | /login | login | Yes |
| GET,POST | /signup | signup | Yes |
| POST | /api/admin/create-doctor | create_doctor_account | Yes |
| GET | /logout | logout | Yes |
| GET | /dashboard | dashboard | Yes |
| GET | /doctor-dashboard | doctor_dashboard | Yes |
| GET | /admin-dashboard | admin_dashboard | Yes |
| GET | /lab-dashboard | lab_dashboard | Yes |
| POST | /api/admin/create-lab | create_lab_account | Yes |
| GET | /appointment | appointment_page | Yes |
| GET | /inventory | inventory_page | Yes |
| GET | /patient-flow | patient_flow_page | Yes |
| GET | /diagnostics | diagnostics_page | Yes |
| GET | /api/appointments | get_appointments | Yes |
| GET | /api/appointments/stats | appointment_stats | Yes |
| POST | /api/appointments/create | create_appointment_api | Yes |
| GET | /api/appointments/slots | appointment_slots_api | Yes |
| GET | /api/appointments/doctors | get_doctors | Yes |
| DELETE | /api/appointments/&lt;int:appointment_id> | delete_appointment | Yes |
| PUT | /api/appointments/&lt;int:appointment_id>/reschedule | reschedule_appointment_api | Yes |
| GET | /api/departments | get_departments_api | Yes |
| GET | /api/doctors/by-department | doctors_by_department_api | Yes |
| GET | /api/patient/find-doctors | patient_find_doctors_api | Yes |
| GET | /api/patient/profile | patient_profile_api | Yes |
| GET | /api/patient/lab-status | patient_lab_status_api | Yes |
| GET | /api/patient/reports | patient_reports_api | Yes |
| GET | /api/patient/chat-history | patient_chat_history_api | Yes |
| POST | /api/patient/symptom-analyze | patient_symptom_analyze_api | Yes |
| GET | /api/patient/notifications | patient_notifications_api | Yes |
| POST | /api/patient/notifications/&lt;int:notification_id>/read | patient_mark_notification_read_api | Yes |
| POST | /api/patient/notifications/read-all | patient_mark_all_notifications_read_api | Yes |
| GET | /api/notifications | role_notifications_api | Yes |
| POST | /api/notifications/&lt;int:notification_id>/read | role_mark_notification_read_api | Yes |
| POST | /api/notifications/read-all | role_mark_all_notifications_read_api | Yes |
| GET | /api/patient/dashboard-summary | patient_dashboard_summary_api | Yes |
| GET | /api/patient/medical-records | patient_medical_records_api | Yes |
| GET | /api/patient/prescriptions | patient_prescriptions_api | Yes |
| GET | /api/patient/alerts | patient_alerts_api | Yes |
| GET | /report/view/&lt;int:report_id> | view_report_pdf | Yes |
| GET | /reports/&lt;int:report_id>/view | view_report_pdf | Yes |
| GET | /report/download/&lt;int:report_id> | download_report_pdf | Yes |
| GET | /reports/&lt;int:report_id>/download | download_report_pdf | Yes |
| GET | /api/patient/bed-availability | patient_bed_availability_api | Yes |
| POST | /api/patient/emergency | patient_emergency_api | Yes |
| GET,POST,PUT | /api/patient/family | patient_family_api | Yes |
| POST | /api/patient/family/select | patient_family_select_api | Yes |
| GET | /api/inventory | get_inventory | Yes |
| GET | /api/inventory/alerts | inventory_alerts_api | Yes |
| GET | /api/inventory/stats | inventory_stats | Yes |
| POST | /api/inventory/add | add_inventory | Yes |
| POST | /api/inventory/update | update_inventory | Yes |
| POST | /api/inventory/predict | predict_inventory | Yes |
| POST | /api/inventory/approve | approve_inventory | Yes |
| POST | /api/inventory/create | create_inventory_item | Yes |
| DELETE | /api/inventory/&lt;int:item_id> | delete_inventory_item | Yes |
| PUT | /api/inventory/&lt;int:item_id>/update | update_inventory_stock | Yes |
| GET | /api/patient-flow/beds | get_beds | Yes |
| GET | /api/patient-flow/stats | patient_flow_stats | Yes |
| GET | /api/patient-flow/ward-summary | ward_summary | Yes |
| GET | /api/patient-flow/entries | patient_flow_entries_api | Yes |
| GET | /api/patient-flow/queue | patient_flow_queue_api | Yes |
| GET | /api/patient-flow/alerts | patient_flow_alerts_api | Yes |
| GET | /api/patient-flow/timeline/&lt;token> | patient_flow_timeline_api | Yes |
| GET | /api/patient-flow/dashboard | patient_flow_dashboard_api | Yes |
| GET | /api/patient-flow/analytics | patient_flow_analytics_api | Yes |
| POST | /api/patient-flow/register | patient_flow_register_api | Yes |
| POST | /api/patient-flow/transition | patient_flow_transition_api | Yes |
| POST | /api/patient-flow/call-next | patient_flow_call_next_api | Yes |
| POST | /api/patient-flow/allocate | allocate_bed_api | Yes |
| POST | /api/patient-flow/&lt;int:bed_id>/discharge | discharge_patient_api | Yes |
| POST | /api/admin/add-bed | add_bed_api | Yes |
| GET | /api/admin/online-doctors | get_online_doctors | Yes |
| GET | /api/doctor/patients | doctor_patients_api | Yes |
| GET | /api/doctor/patients/search | doctor_patient_search_api | Yes |
| GET | /api/doctor/patients/&lt;int:patient_id>/details | doctor_patient_details_api | Yes |
| GET | /api/doctor/lab-requests | doctor_lab_requests_api | Yes |
| GET | /api/doctor/profile | doctor_profile_api | Yes |
| GET | /api/doctor/analytics | doctor_analytics_api | Yes |
| GET | /api/doctor/availability | doctor_availability_api | Yes |
| GET,POST | /api/doctor/consultations | doctor_consultations_api | Yes |
| GET,POST,PUT | /api/doctor/prescriptions | doctor_prescriptions_api | Yes |
| GET,PUT | /api/doctor/emergency-cases | doctor_emergency_cases_api | Yes |
| POST | /api/doctor/lab-request | doctor_create_lab_request_api | Yes |
| GET,PUT | /api/doctor/lab-reports | doctor_lab_reports_api | Yes |
| PUT | /api/doctor/appointments/&lt;int:appointment_id>/status | doctor_update_appointment_status_api | Yes |
| GET | /api/inventory/expiry-alerts | inventory_expiry_alerts_api | Yes |
| GET | /api/inventory/reorders | inventory_reorders_api | Yes |
| POST | /api/inventory/reorders/&lt;int:item_id>/create | inventory_reorder_create_api | Yes |
| POST | /api/inventory/transfers | inventory_transfer_api | Yes |
| GET | /api/inventory/locations | inventory_locations_api | Yes |
| GET | /api/inventory/suppliers/summary | inventory_supplier_summary_api | Yes |
| GET | /api/inventory/usage-analytics | inventory_usage_analytics_api | Yes |
| GET | /api/inventory/demand-prediction | inventory_demand_prediction_api | Yes |
| GET | /api/inventory/audit-logs | inventory_audit_logs_api | Yes |
| GET | /api/inventory/prescription-check | inventory_prescription_check_api | Yes |
| POST | /api/inventory/prescription-issue | inventory_prescription_issue_api | Yes |
| GET | /api/admin/doctors | admin_doctors_api | Yes |
| GET | /api/admin/patients | admin_patients_api | Yes |
| GET | /api/admin/lab-staff | admin_lab_staff_api | Yes |
| GET | /api/admin/suppliers | admin_suppliers_api | Yes |
| GET | /api/admin/lab-overview | admin_lab_overview_api | Yes |
| GET | /api/admin/analytics | admin_analytics_api | Yes |
| GET,POST | /api/admin/users | admin_users_api | Yes |
| PUT | /api/admin/users/&lt;int:user_id>/status | admin_user_status_api | Yes |
| PUT | /api/admin/users/&lt;int:user_id>/role | admin_user_role_api | Yes |
| DELETE | /api/admin/users/&lt;int:user_id> | admin_user_delete_api | Yes |
| GET,POST | /api/admin/departments | admin_departments_api | Yes |
| PUT,DELETE | /api/admin/departments/&lt;int:dep_id> | admin_department_update_api | Yes |
| GET | /api/admin/doctors/workload | admin_doctors_workload_api | Yes |
| PUT | /api/admin/doctors/&lt;int:doctor_id>/shift | admin_doctor_shift_api | Yes |
| GET | /api/admin/appointments | admin_appointments_api | Yes |
| PUT | /api/admin/appointments/&lt;int:appointment_id> | admin_appointment_update_api | Yes |
| GET | /api/admin/patients/search | admin_patient_search_api | Yes |
| GET | /api/lab/queue | lab_queue_api | Yes |
| GET | /api/lab/summary | lab_summary_api | Yes |
| GET | /api/lab/workload | lab_workload_api | Yes |
| GET | /api/lab/critical-alerts | lab_critical_alerts_api | Yes |
| GET | /api/lab/performance | lab_performance_api | Yes |
| GET | /api/lab/low-stock | lab_low_stock_api | Yes |
| GET | /api/lab/patient-history/&lt;int:patient_id> | lab_patient_history_api | Yes |
| GET | /api/lab/trends/&lt;int:patient_id> | lab_trends_api | Yes |
| POST | /api/lab/tests/&lt;int:test_id>/insights | lab_generate_insights_api | Yes |
| POST,PUT,DELETE | /api/lab/slots | lab_slot_actions_api | Yes |
| POST | /api/lab/packages/create | lab_create_package_api | Yes |
| POST | /api/lab/tests/&lt;int:test_id>/sample-collected | lab_mark_sample_collected_api | Yes |
| POST | /api/lab/tests/&lt;int:test_id>/report-ready | lab_mark_report_ready_api | Yes |
| PUT | /api/lab/tests/&lt;int:test_id>/status | lab_update_status_api | Yes |
| GET,POST | /api/lab/tests/&lt;int:test_id>/results | lab_test_results_api | Yes |
| GET | /api/lab/tests/&lt;int:test_id>/history | lab_test_history_api | Yes |
| GET | /api/lab/tests/&lt;int:test_id>/report-history | lab_test_report_history_api | Yes |
| POST | /api/lab/tests/&lt;int:test_id>/reopen | lab_test_reopen_api | Yes |
| GET | /api/diagnostics/tests | get_tests | Yes |
| GET | /api/diagnostics/stats | diagnostic_stats | Yes |
| POST | /api/diagnostics/add | add_test | Yes |
| POST | /api/diagnostics/update | update_test | Yes |
| POST | /api/diagnostics/upload | upload_report_api | Yes |
| POST | /api/diagnostics/create | create_lab_test | Yes |
| PUT | /api/diagnostics/&lt;int:test_id>/update | update_lab_test_status | Yes |
| GET | /api/diagnostics/report/&lt;int:test_id> | get_report | Yes |
| GET | /api/user-role | get_user_role | Yes |
| POST | /api/chatbot | chatbot | Yes |
| POST | /api/chat | chat_api | Yes |
| POST | /api/role-chatbot | role_chatbot_api | Yes |
| POST | /chat/patient | chat_patient | Yes |
| POST | /chat/doctor | chat_doctor | Yes |
| POST | /chat/admin | chat_admin | Yes |
| POST | /chat/lab | chat_lab | Yes |
| POST | /chat/patient-flow | chat_patient_flow | Yes |
| POST | /chat/diagnostic | chat_diagnostic | Yes |
| GET | /api/role-chat-history | role_chat_history_api | Yes |

## Database schema and row counts

| Table | Original | Current | Definition |
|---|---:|---:|---|
| admin_activity_logs | 14 | 14 | Same |
| app_metadata | 1 | 1 | Same |
| appointments | 2459 | 2462 | Same |
| audit_logs | 488 | 494 | Same |
| bed_allocations | 0 | 0 | Same |
| beds | 52 | 52 | Same |
| billing_records | 320 | 320 | Same |
| chat_history | 359 | 359 | Same |
| chatbot_logs | 350 | 350 | Same |
| consultations | 22 | 22 | Same |
| critical_alerts | 0 | 0 | Same |
| departments | 16 | 16 | Same |
| diagnostic_insights | 0 | 0 | Same |
| diagnostic_records | 0 | 0 | Same |
| doctor_availability | 12 | 12 | Same |
| doctor_slots | 2127 | 2128 | Same |
| doctors | 68 | 68 | Same |
| emergency_cases | 5 | 5 | Same |
| emergency_events | 0 | 0 | Same |
| family_members | 10 | 10 | Same |
| flow_alerts | 2 | 2 | Same |
| inventory_audit_logs | 1 | 1 | Same |
| inventory_categories | 8 | 8 | Same |
| inventory_items | 16 | 16 | Same |
| inventory_location_stock | 33 | 33 | Same |
| inventory_locations | 6 | 6 | Same |
| inventory_transfer_logs | 0 | 0 | Same |
| inventory_usage_events | 0 | 0 | Same |
| lab_action_audit | 11 | 11 | Same |
| lab_appointments | 6 | 6 | Same |
| lab_inventory_usage | 0 | 0 | Same |
| lab_orders | 522 | 522 | Same |
| lab_package_items | 16 | 16 | Same |
| lab_packages | 5 | 5 | Same |
| lab_report_versions | 5 | 5 | Same |
| lab_reports | 492 | 492 | Same |
| lab_slots | 315 | 315 | Same |
| lab_staff | 6 | 6 | Same |
| lab_status_history | 522 | 522 | Same |
| lab_test_categories | 5 | 5 | Same |
| lab_test_requests | 534 | 534 | Same |
| lab_test_results | 384 | 384 | Same |
| lab_tests | 534 | 534 | Same |
| labs | 6 | 6 | Same |
| low_stock_alerts | 6 | 6 | Same |
| medical_records | 370 | 370 | Same |
| medication_reminders | 640 | 640 | Same |
| notifications | 763 | 766 | Same |
| orders | 6 | 6 | Same |
| package_requests | 2 | 2 | Same |
| patient_chat_state | 2 | 2 | Same |
| patient_flow_entries | 11 | 11 | Same |
| patient_flow_queue | 11 | 11 | Same |
| patient_flow_transitions | 13 | 13 | Same |
| patient_medical_history | 198 | 198 | Same |
| patient_movements | 9256 | 9256 | Same |
| patients | 990 | 990 | Same |
| payment_records | 320 | 320 | Same |
| platform_changes | - | 1 | Added |
| platform_failures | - | 1 | Added |
| platform_sessions | - | 2 | Added |
| predictive_alerts | 224 | 224 | Same |
| prescriptions | 699 | 699 | Same |
| purchase_records | 16 | 16 | Same |
| queues | 7832 | 7832 | Same |
| reorder_requests | 16 | 16 | Same |
| report_files | 0 | 0 | Same |
| reports | 275 | 275 | Same |
| role_chat_history | 220 | 220 | Same |
| sqlite_sequence | 62 | 62 | Same |
| staff_members | 3 | 3 | Same |
| stock_batches | 17 | 17 | Same |
| stock_issue_records | 16 | 16 | Same |
| suppliers | 6 | 6 | Same |
| symptom_analysis_history | 125 | 125 | Same |
| users | 1071 | 1071 | Same |