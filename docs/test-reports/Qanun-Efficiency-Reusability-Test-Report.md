# گزارش تست‌های کارایی (Efficiency) و قابلیت استفاده مجدد (Reusability)

**سامانه مدیریت فروش و انبارداری داروخانه «قانون» — پروژه درس مهندسی نرم‌افزار**
**انجام‌دهنده تست‌ها: طناز معنوی — گروه ۵**

## ۱. کاری که انجام شد

برای دو ویژگی کیفی سامانه قانون، تست با چارچوب pytest نوشته و اجرا شد: کارایی (Efficiency) با ۸ تست و قابلیت استفاده مجدد (Reusability) با ۱۰ تست؛ در مجموع **۱۸ تست** که هر ۱۸ تست در اجرا روی آخرین نسخه مخزن گیت‌هاب پروژه (کامیت b8fd292) قبول شدند: **18 passed**، بدون شکست و بدون خطا.

## ۲. تست‌های کارایی (EFF-01 تا EFF-08)

معیار اصلی کارایی در این پروژه سقف دو ثانیه برای عملیات اصلی است. هر تست زمان اجرای یک عملیات واقعی را اندازه می‌گیرد و با سقف مجاز مقایسه می‌کند.

| تست | چه چیزی بررسی شد | نتیجه |
|---|---|---|
| test_eff01_search_under_two_seconds | جست‌وجوی دارو در کمتر از دو ثانیه | قبول |
| test_eff02_dashboard_under_two_seconds | بارگذاری داشبورد در کمتر از دو ثانیه | قبول |
| test_eff03_sales_quote_under_two_seconds | پیش‌فاکتور فروش در کمتر از دو ثانیه | قبول |
| test_eff04_sales_commit_under_two_seconds | ثبت نهایی فروش در کمتر از دو ثانیه | قبول |
| test_eff05_fefo_query_uses_index | استفاده پرس‌وجوی FEFO از ایندکس پایگاه داده | قبول |
| test_eff06_revision_poll_is_cheap | ارزان بودن بررسی نسخه اطلاعات (revision) برای همگام‌سازی | قبول |
| test_eff07_search_at_scale_under_two_seconds | جست‌وجو در حجم بالای داده در کمتر از دو ثانیه | قبول |
| test_eff08_http_health_and_rpc_under_two_seconds | پاسخ سلامت و فراخوانی HTTP در کمتر از دو ثانیه | قبول |

## ۳. تست‌های قابلیت استفاده مجدد (REU-01 تا REU-10)

در این تست‌ها بررسی شد که اجزای سامانه طوری طراحی شده‌اند که در بخش‌های مختلف دوباره استفاده شوند و منطق تکراری در چند جا نوشته نشده باشد.

| تست | چه چیزی بررسی شد | نتیجه |
|---|---|---|
| test_reu01_service_reuses_core_mixins | استفاده لایه سرویس از میکسین‌های هسته (core) | قبول |
| test_reu02_public_service_api_surface_is_reusable | قابل استفاده مجدد بودن واسط عمومی سرویس | قبول |
| test_reu03_api_dispatch_reusable_without_socket | قابل استفاده بودن توزیع‌کننده API بدون سوکت شبکه | قبول |
| test_reu04_generic_dotted_command_mapping | نگاشت عمومی دستورها با نام نقطه‌ای | قبول |
| test_reu05_shared_ui_helpers_reused_by_pages | استفاده صفحه‌ها از توابع کمکی مشترک رابط کاربری | قبول |
| test_reu06_shared_validation_helpers_reused_by_core | استفاده هسته از توابع اعتبارسنجی مشترک | قبول |
| test_reu07_database_context_managers_reusable | قابل استفاده مجدد بودن مدیریت‌کننده‌های زمینه پایگاه داده | قبول |
| test_reu08_database_guard_triggers_reused | استفاده مجدد از تریگرهای محافظ پایگاه داده | قبول |
| test_reu09_http_transport_helper_reused | استفاده مجدد از تابع انتقال HTTP | قبول |
| test_reu10_central_ui_theme_reused | استفاده همه صفحه‌ها از پوسته مرکزی رابط کاربری | قبول |

## ۴. نتیجه اجرا

```
18 passed
```

فایل‌های تست در پوشه `tests` قرار دارند و با دستور زیر اجرا می‌شوند:

```
python -m pytest tests/test_efficiency.py tests/test_reusability.py -v
```
