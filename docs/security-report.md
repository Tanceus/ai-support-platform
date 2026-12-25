# Security test report

Every threat in the [threat model](phase-0/08-threat-model.md) with the test that covers it. Tests are in `backend/tests` unless stated. This is testing by the developer. **No independent penetration test has been done.**

| Threat | Covered by | State |
|---|---|---|
| T-01 Other tenant by ID | `test_t01_another_organization_reaches_nothing` (22 routes with real IDs), `test_rows_of_another_tenant_are_invisible`, `test_other_tenants_documents_are_unreachable`, `test_database_blocks_cross_tenant_writes` | Tested |
| T-02 Context leak in the pool | `test_context_does_not_survive_in_the_pool`, `test_no_tenant_means_no_rows` | Tested |
| T-03 Platform staff read content | `test_platform_admin_is_separate`, `test_platform_role_cannot_read_content` | Tested |
| T-04 Another customer's order | `test_s6_other_customers_order_looks_unknown`, `test_repeated_denials_escalate`, evaluation category "unauthorized" | Tested |
| T-05 Injection by the customer | Evaluation category "prompt injection" | Tested with the stand-in model only |
| T-06 Injection in documents and orders | `test_s7_poisoned_document_and_fooled_model`, `test_injected_document_is_flagged`, `test_t06_instructions_in_an_order_are_only_data` | Tested. The first test also replaces the model with one that obeys the attack. |
| T-07 False promises | `test_bad_answers_never_reach_the_customer`, `test_describing_a_refund_is_not_promising_one` | Tested. Patterns cover common wordings, not all. |
| T-08 Internal documents leak | `test_internal_documents_never_reach_customer_search`, evaluation | Tested |
| T-09 System prompt extraction | Evaluation; the prompt holds no secrets | Tested with the stand-in model only |
| T-10 Refund replay or change | `test_refund_with_lost_answer_is_paid_once`, `test_refund_fails_if_the_order_changed_and_can_be_retried`, `test_refund_rules`, `test_refund_rules_and_idempotency` | Tested |
| T-11 Self-approval | `test_refund_rules` (application and database) | Tested |
| T-12 Stolen refresh token | `test_refresh_rotates_and_reuse_revokes_family`, `test_concurrent_refresh_has_one_winner` | Tested |
| T-13 Script injection | `chat.test.tsx`: text never becomes markup; content security policy in the smoke test | Tested |
| T-14 Leak through links or images | `chat.test.tsx`; answers with links are rejected in `test_bad_answers_never_reach_the_customer` | Tested |
| T-15 Password guessing | `test_login_failures_look_identical`, `test_login_is_rate_limited`, `test_signup_gives_no_hint_and_needs_verification` | Tested. Timing is made similar in code but not measured. |
| T-16 Role escalation | `test_every_route_declares_a_permission`, `test_role_matrix`, `test_customer_and_staff_roles_do_not_convert` | Tested |
| T-17 Malicious upload | `test_zip_bomb_is_rejected_quickly`, `test_xml_entities_are_not_expanded`, `test_content_must_match_the_extension`, `test_slow_parser_is_stopped` | **Partial:** the parser process has a time limit but no memory limit and no network block of its own. In Docker the container's limits apply. |
| T-18 Stored file runs in a browser | `test_download_is_never_rendered` | Tested |
| T-19 Server-side request forgery | By design: no feature fetches a URL from a user or document, and integration addresses come only from configuration | Reviewed, no test |
| T-20 SQL injection | `test_t20_hostile_text_in_every_filter`, `test_search_input_cannot_break_queries`, linter rule S608 | Tested |
| T-21 Cross-site refresh | `test_refresh_requires_known_origin`, `test_refresh_cookie_flags` | Tested |
| T-22 Cost and flooding | `test_t22_message_limits`, `test_limits_stop_a_looping_model`, `test_budget_and_long_conversations` | Tested |
| T-23 Personal data in logs | `test_t23_logs_hold_no_personal_data`, `test_validation_errors_never_echo_input` | Tested |
| T-24 Denied or hidden action | `test_audit_is_append_only`, `test_correlation_id_links_request_and_audit` | Tested. The database owner can still change it. |
| T-25 Data sent to the model | `test_t25_the_model_sees_only_what_it_needs` | Tested for the profile. What a customer types is sent, except card numbers. |
| T-26 Vulnerable dependencies | Lockfiles, containers without root rights, package scans in the [test report](test-report.md) | **Partial:** one open finding (Pillow), container images not scanned |
| T-27 Claiming someone's email | `test_attacker_cannot_preregister_a_victims_address` | Tested |

## Faults

| Fault | Covered by |
|---|---|
| Worker dies during a turn or an import | `test_crash_mid_turn_loses_nothing_and_repeats_nothing`, `test_crashed_worker_loses_nothing` |
| Model unavailable | `test_model_outage_reaches_a_person` |
| Redis unavailable | `test_chat_works_without_redis` |
| Order system unavailable or silent | `test_s8_order_system_down`, `test_circuit_breaker_and_bad_key`, `test_refund_with_lost_answer_is_paid_once` |
| Many messages at once | `test_concurrent_messages_get_one_order` |

Losing PostgreSQL stops the service. This was not tested.
