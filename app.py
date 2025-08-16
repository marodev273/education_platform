import os
import uuid
import os.path as op
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory, jsonify, session
from markupsafe import Markup
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from flask_admin import Admin, AdminIndexView, BaseView, expose
from flask_admin.contrib.sqla import ModelView
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from flask_admin.form import FileUploadField
from wtforms_sqlalchemy.fields import QuerySelectField
from wtforms.fields import SelectField, SelectMultipleField
from wtforms.fields import PasswordField
from flask_admin.model.fields import InlineModelFormField
from wtforms import Form, StringField, SelectField, PasswordField
from wtforms.validators import DataRequired, Optional
from wtforms.validators import Optional
from flask_admin.model.form import InlineFormAdmin
from wtforms.validators import DataRequired
from flask_admin.model.widgets import XEditableWidget
from wtforms.widgets import ListWidget, CheckboxInput
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from.views import VideoWatchView, PageViewLogView, VideoStatsView
import google.oauth2.credentials
from models import db, User, Teacher, Course, Video, VideoWatch, PurchaseOrder, Subject, PageViewLog
os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'


basedir = os.path.abspath(os.path.dirname(__file__))

# --- 1. إعدادات التطبيق الرئيسية ---
app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(basedir, 'site.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = 'a_new_secret_key_for_the_project'
file_path = op.join(op.dirname(__file__), 'uploads')
receipt_path = op.join(op.dirname(__file__), 'uploads/receipts')
app.config['UPLOAD_FOLDER'] = file_path
app.config['RECEIPT_UPLOAD_FOLDER'] = receipt_path
os.makedirs(file_path, exist_ok=True)
os.makedirs(receipt_path, exist_ok=True)
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024
CLIENT_SECRETS_FILE = "client_secret.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
API_SERVICE_NAME = "youtube"
API_VERSION = "v3"

# --- 2. تهيئة الإضافات ---
db.init_app(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'يرجى تسجيل الدخول للوصول إلى هذه الصفحة.'
login_manager.login_message_category = 'info'

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

# --- 3. تعريف الدوال المساعدة ---
def generate_unique_filename(model, file_data):
    ext = op.splitext(file_data.filename)[1]
    return f"{uuid.uuid4().hex}{ext}"

# --- 4. تعريف صلاحيات الأدوار (Decorators) ---
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'admin':
            flash('ليس لديك الصلاحية للوصول إلى هذه الصفحة.', 'error')
            return redirect(url_for('home'))
        return f(*args, **kwargs)
    return decorated_function

# --- 5. تعريف واجهات لوحة التحكم ---
class MyAdminIndexView(AdminIndexView):
    def is_accessible(self):
        return current_user.is_authenticated and current_user.role == 'admin'
    def inaccessible_callback(self, name, **kwargs):
        return redirect(url_for('login'))
    @expose('/')
    def index(self):
        user_count = User.query.filter_by(role='student').count()
        teacher_count = Teacher.query.count()
        course_count = Course.query.count()
        return self.render('admin/dashboard.html', user_count=user_count, teacher_count=teacher_count, course_count=course_count)

class AdminModelView(ModelView):
    def is_accessible(self):
        return current_user.is_authenticated and current_user.role == 'admin'
    def inaccessible_callback(self, name, **kwargs):
        return redirect(url_for('login'))

class UserEditForm(Form):
    full_name = StringField('الاسم الكامل')
    phone = StringField('رقم الهاتف')
    parent_phone = StringField('رقم هاتف ولي الأمر')
    governorate = StringField('المحافظة')
    grade = StringField('الصف')
    branch = StringField('الشعبة')
    status = SelectField('الحالة', choices=[('pending_approval', 'بانتظار الموافقة'), ('active', 'مفعل')])
    role = SelectField('الدور', choices=[('student', 'طالب'), ('teacher', 'مدرس'), ('admin', 'مدير')])
    # حقل كلمة المرور اختياري
    password = PasswordField('كلمة مرور جديدة (اتركه فارغاً لعدم التغيير)', [Optional()])

class UserForm(Form):
    full_name = StringField('الاسم الكامل', validators=[DataRequired()])
    phone = StringField('رقم الهاتف', validators=[DataRequired()])
    parent_phone = StringField('رقم هاتف ولي الأمر', validators=[DataRequired()])
    governorate = StringField('المحافظة', validators=[DataRequired()])
    grade = StringField('الصف', validators=[DataRequired()])
    branch = StringField('الشعبة (اختياري)')
    status = SelectField('الحالة', choices=[('pending_approval', 'بانتظار الموافقة'), ('active', 'مفعل')], validators=[DataRequired()])
    role = SelectField('الدور', choices=[('student', 'طالب'), ('teacher', 'مدرس'), ('admin', 'مدير')], validators=[DataRequired()])
    # حقل كلمة المرور اختياري عند التعديل، وإجباري عند الإنشاء
    password = PasswordField('كلمة المرور', validators=[Optional()])

class UserView(AdminModelView):
    # --- دوال العرض والتنسيق تبقى كما هي ---
    def _action_formatter(view, context, model, name):
        if model.status == 'pending_approval':
            approve_url = url_for('approve_user', user_id=model.id)
            reject_url = url_for('reject_user', user_id=model.id)
            return Markup(f'<a href="{approve_url}" class="btn btn-success btn-xs">قبول</a> <a href="{reject_url}" class="btn btn-danger btn-xs" style="margin-left: 5px;">رفض</a>')
        elif model.status == 'active': return Markup('<span class="label label-success">مفعل</span>')
        return "لا يوجد إجراء"

    # --- إعدادات العرض الأساسية ---
    can_create = True
    can_edit = True
    column_list = ('full_name', 'phone', 'grade', 'status', 'role', 'actions')
    column_labels = {'full_name': 'الاسم', 'phone': 'الهاتف', 'grade': 'الصف', 'status': 'الحالة', 'role': 'الدور', 'actions': 'إجراءات'}
    column_formatters = {'actions': _action_formatter}

    # 2. إخبار Flask-Admin باستخدام الفورم المخصص
    form = UserForm

    # 3. منطق حفظ كلمة المرور الجديدة
    def on_model_change(self, form, model, is_created):
        # إذا تم إدخال كلمة مرور جديدة في الفورم
        if form.password.data:
            model.password_hash = generate_password_hash(form.password.data)
        # في حال إنشاء مستخدم جديد، يجب إدخال كلمة مرور
        elif is_created:
            if not form.password.data:
                flash('كلمة المرور مطلوبة عند إنشاء مستخدم جديد.', 'error')
                raise ValueError("Password is required for new user")
            model.password_hash = generate_password_hash(form.password.data)


class TeacherView(AdminModelView):
    column_list = ['name', 'user', 'subjects_taught']
    column_labels = {'name': 'اسم المدرس', 'user': 'الحساب المرتبط', 'subjects_taught': 'المواد'}
    form_columns = ['name', 'photo', 'user', 'subjects_taught', 'grades_taught', 'branch_specialization']
    def user_query_factory(): return User.query.filter((User.role == 'teacher') | (User.role == 'admin')).all()
    form_extra_fields = {'user': QuerySelectField(label='ربط بحساب مستخدم', query_factory=user_query_factory, get_label='full_name', allow_blank=True, blank_text='-- لا يوجد --')}
    form_overrides = {'photo': FileUploadField}
    form_args = {'photo': {'label': 'صورة المدرس', 'base_path': file_path, 'namegen': generate_unique_filename}}

# app.py

class CourseView(AdminModelView):
    def teacher_query_factory(): 
        return Teacher.query.all()
    
    def get_teacher_label(teacher):
        photo_url = url_for('uploaded_file', filename=teacher.photo or 'default_teacher.png')
        return Markup(f"<img src='{photo_url}' style='width: 30px; height: 30px; border-radius: 50%; margin-left: 10px;'>{teacher.name}")

    form_columns = ['title', 'description', 'grade', 'teacher', 'subject_name', 'thumbnail', 'is_paid', 'price']
    column_list = ('title', 'grade', 'teacher', 'subject_name', 'is_paid', 'price')
    column_labels = {'title': 'عنوان الكورس', 'grade': 'الصف', 'teacher': 'المدرس', 'subject_name': 'المادة', 'is_paid': 'مدفوع؟', 'price': 'السعر'}
    column_filters = ('grade', 'teacher', 'subject_name', 'is_paid')
    
    form_extra_fields = {
        'teacher': QuerySelectField(
            label='المدرس', 
            query_factory=teacher_query_factory, 
            get_label=get_teacher_label, 
            allow_blank=False
        )
    }
    
    form_overrides = {
        'thumbnail': FileUploadField,
        'grade': SelectField,
        'subject_name': SelectField
    }

    form_args = {
        'thumbnail': {
            'label': 'الصورة المصغرة', 
            'base_path': file_path, 
            'namegen': generate_unique_filename,
            'allowed_extensions': ('jpg', 'jpeg', 'png')
        },
        'grade': {
            'label': 'الصف الدراسي',
            'choices': [
                ('الصف الأول الثانوي', 'الصف الأول الثانوي'), 
                ('الصف الثاني الثانوي', 'الصف الثاني الثانوي'),
                ('الصف الثالث الثانوي', 'الصف الثالث الثانوي')
            ]
        }
    }
    
    create_template = 'admin/course_create_custom.html'
    edit_template = 'admin/course_create_custom.html'

    # --- هذا هو الجزء المصحح ---
    # نقوم بإعادة تعريف دوال إنشاء الفورم لتعبئة خيارات المواد الدراسية
    
    def get_subject_choices(self):
        # هذه الدالة تجلب المواد من قاعدة البيانات
        with app.app_context():
            subjects = db.session.query(Subject.name, Subject.name).order_by(Subject.name).all()
            if subjects:
                return subjects
            # خيارات احتياطية في حال عدم وجود مواد في قاعدة البيانات
            return [('اللغة العربية', 'اللغة العربية'), ('اللغة الإنجليزية', 'اللغة الإنجليزية')]

    def create_form(self):
        form = super(CourseView, self).create_form()
        form.subject_name.choices = self.get_subject_choices()
        return form

    def edit_form(self, obj):
        form = super(CourseView, self).edit_form(obj)
        form.subject_name.choices = self.get_subject_choices()
        return form
    
class VideoForm(Form):
    title = StringField('عنوان الفيديو', validators=[DataRequired()])
    # QuerySelectField يستخدم لجلب البيانات من جدول آخر (جدول الكورسات)
    course = QuerySelectField('الكورس', query_factory=lambda: Course.query.all(), get_label='title', validators=[DataRequired()])
    video_type = SelectField('نوع الفيديو', choices=[('local', 'ملف مباشر'), ('youtube', 'يوتيوب')], validators=[DataRequired()])
    # الحقول التالية للعرض فقط، لا يتم تعديلها يدوياً هنا
    video_url = StringField('مسار الملف (للعرض فقط)', render_kw={'readonly': True})
    youtube_video_id = StringField('معرف يوتيوب (للعرض فقط)', render_kw={'readonly': True})


    
class VideoAdminView(AdminModelView):
    can_create = False
    can_edit = True # التأكد من تفعيل إمكانية التعديل

    # --- إعدادات العرض في الجدول ---
    def _actions_formatter(view, context, model, name):
        stats_url = url_for('video_stats.details', video_id=model.id)
        # نضيف رابط التعديل الافتراضي بجانب زر الإحصائيات
        edit_url = url_for('.edit_view', id=model.id, url=url_for('.index_view'))
        return Markup(f'''
            <a href="{edit_url}" class="btn btn-default btn-xs">تعديل</a>
            <a href="{stats_url}" class="btn btn-info btn-xs">الإحصائيات</a>
        ''')

    column_list = ('title', 'course', 'video_type', 'actions')
    column_labels = {'title': 'عنوان الفيديو', 'course': 'الكورس', 'video_type': 'نوع الفيديو', 'actions': 'الإجراءات'}
    column_formatters = {'actions': _actions_formatter}

    # 2. إخبار Flask-Admin باستخدام الفورم المخصص
    form = VideoForm

# app.py

# ... (الكود السابق في الملف يبقى كما هو)

# هذا هو القسم الجديد والمستقل لإنشاء الفيديوهات (النسخة الكاملة)
class VideoCreatorView(BaseView):
    def is_accessible(self):
        return current_user.is_authenticated and current_user.role == 'admin'
        
    def is_visible(self):
        return current_user.is_authenticated and current_user.role == 'admin'
    
    @expose('/')
    def index(self):
        return self.render('admin/video_chooser.html')

    @expose('/local', methods=['GET', 'POST'])
    def local_upload(self):
        courses = Course.query.all()
        if request.method == 'POST':
            video_file = request.files.get('video_file')
            if not video_file:
                flash('الرجاء اختيار ملف فيديو.', 'danger'); return redirect(request.url)

            filename = generate_unique_filename(None, video_file)
            video_file.save(os.path.join(file_path, filename))

            new_video = Video(
                title=request.form.get('title'),
                course_id=request.form.get('course_id'),
                video_type='local',
                video_url=filename
            )
            db.session.add(new_video)
            db.session.commit()
            flash('تم رفع الفيديو المباشر بنجاح!', 'success')
            return redirect(url_for('video_admin.index_view'))
        return self.render('admin/local_video_upload.html', courses=courses)

    @expose('/youtube', methods=['GET', 'POST'])
    def youtube_upload(self):
        if 'credentials' not in session:
            return self.render('admin/youtube_upload.html', credentials=False, courses=[])
        
        courses = Course.query.all()
        if request.method == 'POST':
            video_file = request.files.get('video_file')
            if not video_file:
                flash('الرجاء اختيار ملف فيديو.', 'danger'); return redirect(request.url)
            
            temp_path = os.path.join(file_path, secure_filename(video_file.filename))
            video_file.save(temp_path)
            
            try:
                credentials = google.oauth2.credentials.Credentials(**session['credentials'])
                youtube = build(API_SERVICE_NAME, API_VERSION, credentials=credentials)
                body = {
                    'snippet': {
                        'title': request.form.get('title'),
                        'description': request.form.get('description'),
                        'categoryId': '27' # 27 هو تصنيف "التعليم"
                    },
                    'status': {'privacyStatus': 'unlisted'}
                }
                insert_request = youtube.videos().insert(
                    part=','.join(body.keys()),
                    body=body,
                    media_body=MediaFileUpload(temp_path, chunksize=-1, resumable=True)
                )
                response = insert_request.execute()
                
                new_video = Video(
                    title=response['snippet']['title'],
                    youtube_video_id=response['id'],
                    course_id=request.form.get('course_id'),
                    video_type='youtube'
                )
                db.session.add(new_video)
                db.session.commit()
                flash(f"تم رفع الفيديو '{response['snippet']['title']}' بنجاح!", 'success')
            except Exception as e:
                flash(f'حدث خطأ أثناء الرفع: {e}', 'danger')
            finally:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            
            return redirect(url_for('video_admin.index_view'))
            
        return self.render('admin/youtube_upload.html', credentials=True, courses=courses)

    @expose('/authorize')
    def authorize(self):
        flow = Flow.from_client_secrets_file(
            CLIENT_SECRETS_FILE,
            scopes=SCOPES,
            redirect_uri=url_for('video_creator.oauth2callback', _external=True)
        )
        authorization_url, state = flow.authorization_url(
            access_type='offline',
            include_granted_scopes='true'
        )
        session['state'] = state
        return redirect(authorization_url)

    @expose('/oauth2callback')
    def oauth2callback(self):
        state = session['state']
        flow = Flow.from_client_secrets_file(
            CLIENT_SECRETS_FILE,
            scopes=SCOPES,
            state=state,
            redirect_uri=url_for('video_creator.oauth2callback', _external=True)
        )
        flow.fetch_token(authorization_response=request.url)
        credentials = flow.credentials
        session['credentials'] = {
            'token': credentials.token,
            'refresh_token': credentials.refresh_token,
            'token_uri': credentials.token_uri,
            'client_id': credentials.client_id,
            'client_secret': credentials.client_secret,
            'scopes': credentials.scopes
        }
        return redirect(url_for('video_creator.youtube_upload'))
    
    @expose('/details/<int:video_id>')
    def details(self, video_id):
        video = db.session.get(Video, video_id)
        if not video:
            flash('الفيديو غير موجود.', 'error')
            return redirect(url_for('video_admin.index_view'))
        
        watch_logs = VideoWatch.query.filter_by(video_id=video_id).order_by(VideoWatch.last_watched.desc()).all()
        return self.render('admin/video_stats.html', video=video, watch_logs=watch_logs)



# --- 6. إضافة الواجهات إلى لوحة التحكم ---
admin = Admin(app, name='لوحة التحكم', template_mode='bootstrap3', index_view=MyAdminIndexView())
admin.add_view(UserView(User, db.session, name='المستخدمون'))
admin.add_view(TeacherView(Teacher, db.session, name='المدرسون'))
admin.add_view(CourseView(Course, db.session, name='الكورسات'))
admin.add_view(VideoAdminView(Video, db.session, name='إدارة الفيديوهات', endpoint='video_admin'))
admin.add_view(VideoCreatorView(name='إضافة فيديو جديد', endpoint='video_creator'))
admin.add_view(VideoWatchView(VideoWatch, db.session, name='تفاعل الطلاب'))
admin.add_view(PageViewLogView(PageViewLog, db.session, name='تتبع الصفحات')) 
admin.add_view(VideoStatsView(name='إحصائيات الفيديو', endpoint='video_stats'))


# app.py

class VideoStatsView(BaseView):
    def is_accessible(self):
        return current_user.is_authenticated and current_user.role == 'admin'

    def is_visible(self):
        return False

    @expose('/')
    def index(self):
        return redirect(url_for('video_admin.index_view'))

    @expose('/details/<int:video_id>')
    def details(self, video_id):
        video = db.session.get(Video, video_id)
        if not video:
            flash('الفيديو غير موجود.', 'error')
            return redirect(url_for('video_admin.index_view'))
        
        watch_logs = VideoWatch.query.filter_by(video_id=video_id).order_by(VideoWatch.last_watched.desc()).all()
        return self.render('admin/video_stats.html', video=video, watch_logs=watch_logs)

class VideoWatchView(AdminModelView):
    can_create = False
    can_edit = False
    can_delete = False
    column_list = ('user', 'video', 'watch_count', 'max_progress', 'last_watched')
    column_labels = {'user': 'الطالب', 'video': 'الفيديو', 'watch_count': 'عدد المشاهدات', 'max_progress': 'نسبة المشاهدة', 'last_watched': 'آخر مشاهدة'}
    column_formatters = {'max_progress': lambda v, c, m, n: f'{m.max_progress}%'}
    column_filters = ('user', 'video', 'last_watched')
    column_default_sort = ('last_watched', True)

class PageViewLogView(AdminModelView):
    can_create = False
    can_edit = False
    column_list = ('user', 'url', 'duration_seconds', 'timestamp')
    column_labels = {'user': 'الطالب', 'url': 'رابط الصفحة', 'duration_seconds': 'مدة البقاء (ثواني)', 'timestamp': 'الوقت'}
    column_filters = ('user', 'url')

# --- (الكود التالي يجب أن يكون موجوداً بالفعل) ---

# --- 6. إضافة الواجهات إلى لوحة التحكم ---
admin = Admin(app, name='لوحة التحكم', template_mode='bootstrap3', index_view=MyAdminIndexView())

class PageViewLogView(AdminModelView):
    # إعدادات لمنع التعديل المباشر
    can_create = False
    can_edit = False

    # تحديد الأعمدة
    column_list = ('user', 'url', 'duration_seconds', 'timestamp')
    column_labels = {'user': 'الطالب', 'url': 'رابط الصفحة', 'duration_seconds': 'مدة البقاء (ثواني)', 'timestamp': 'الوقت'}
    
    # إضافة فلاتر
    column_filters = ('user', 'url')

# --- (الكود التالي يجب أن يكون موجوداً بالفعل) ---

# --- 6. إضافة الواجهات إلى لوحة التحكم ---
admin = Admin(app, name='لوحة التحكم', template_mode='bootstrap3', index_view=MyAdminIndexView())


# --- تأكد من إضافة هذا السطر لتسجيل صفحة الإحصائيات ---
admin.add_view(VideoStatsView(name='إحصائيات الفيديو', endpoint='video_stats'))

# ... (Add your other admin views like PurchaseOrderView, etc.) ...

# --- 7. تعريف دوال الموقع (Routes) ---
@app.route('/')
def home():
    teachers = Teacher.query.all()
    latest_courses = Course.query.order_by(Course.id.desc()).limit(3).all()
    return render_template('index.html', teachers=teachers, latest_courses=latest_courses)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated: return redirect(url_for('home'))
    if request.method == 'POST':
        user = User.query.filter_by(phone=request.form.get('phone')).first()
        if user and check_password_hash(user.password_hash, request.form.get('password')):
            if user.status == 'active':
                login_user(user, remember=True)
                if user.role == 'admin': return redirect(url_for('admin.index'))
                # You can add a redirect for teachers here later
                return redirect(url_for('dashboard'))
            else:
                flash('حسابك في انتظار المراجعة والتفعيل.', 'info')
        else:
            flash('رقم الهاتف أو كلمة المرور غير صحيحة.', 'error')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated: return redirect(url_for('home'))
    if request.method == 'POST':
        # ... (Your full registration logic) ...
        hashed_password = generate_password_hash(request.form.get('password'))
        new_user = User(
            full_name=request.form.get('full_name'),
            phone=request.form.get('phone'),
            parent_phone=request.form.get('parent_phone'),
            governorate=request.form.get('governorate'),
            grade=request.form.get('grade'),
            branch=request.form.get('branch'),
            password_hash=hashed_password,
        )
        db.session.add(new_user)
        db.session.commit()
        flash('تم إنشاء حسابك بنجاح! سيتم تفعيله من قبل الإدارة قريبًا.', 'success')
        return redirect(url_for('login'))
    return render_template('register.html', form_data={})

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('home'))

@app.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html', courses=current_user.enrolled_courses)


@app.route('/courses')
@login_required
def list_courses():
    grade_filter = request.args.get('grade')
    query = Course.query
    if grade_filter:
        query = query.filter_by(grade=grade_filter)
    courses = query.order_by(Course.id.desc()).all()
    return render_template('courses.html', courses=courses, selected_grade=grade_filter)

@app.route('/teacher/<int:teacher_id>/courses')
@login_required
def teacher_courses(teacher_id):
    teacher = db.session.get(Teacher, teacher_id)
    if not teacher:
        flash('المدرس المطلوب غير موجود.', 'error')
        return redirect(url_for('home'))
    return render_template('teacher_courses.html', teacher=teacher, courses=teacher.courses)

@app.route('/course/<int:course_id>')
@login_required
def course_details(course_id):
    course = db.session.get(Course, course_id)
    if not course: 
        flash('الكورس المطلوب غير موجود.', 'error')
        return redirect(url_for('list_courses'))
    
    # اسمح للمدير والمدرس بالدخول دائماً
    if current_user.role in ['admin', 'teacher']:
        return render_template('course_details.html', course=course)

    # الطلاب يجب أن يكونوا مشتركين
    if course in current_user.enrolled_courses or not course.is_paid:
        return render_template('course_details.html', course=course)
    else:
        return redirect(url_for('purchase_course', course_id=course.id))

@app.route('/enroll/<int:course_id>', methods=['POST'])
@login_required
def enroll(course_id):
    course = db.session.get(Course, course_id)
    if course and not course.is_paid:
        if course not in current_user.enrolled_courses:
            current_user.enrolled_courses.append(course)
            db.session.commit()
            flash(f'لقد اشتركت بنجاح في كورس "{course.title}" المجاني!', 'success')
        return redirect(url_for('course_details', course_id=course.id))
    return redirect(url_for('list_courses'))

@app.route('/purchase/<int:course_id>', methods=['GET', 'POST'])
@login_required
def purchase_course(course_id):
    course = db.session.get(Course, course_id)
    if not course or not course.is_paid:
        flash('هذا الكورس غير متاح للشراء.', 'error')
        return redirect(url_for('list_courses'))
    if request.method == 'POST':
        file = request.files.get('receipt')
        if file:
            filename = generate_unique_filename(None, file)
            file.save(os.path.join(app.config['RECEIPT_UPLOAD_FOLDER'], filename))
            new_order = PurchaseOrder(user_id=current_user.id, course_id=course.id, receipt_image_url=filename)
            db.session.add(new_order)
            db.session.commit()
            flash('تم إرسال طلب الشراء بنجاح.', 'success')
            return redirect(url_for('list_courses'))
    return render_template('purchase_course.html', course=course)

@app.route('/edit_profile', methods=['GET', 'POST'])
@login_required
def edit_profile():
    if request.method == 'POST':
        current_user.full_name = request.form.get('full_name')
        current_user.parent_phone = request.form.get('parent_phone')
        db.session.commit()
        flash('تم تحديث بياناتك بنجاح!', 'success')
        return redirect(url_for('dashboard'))
    return render_template('edit_profile.html')

# --- وأضف أيضاً الدوال المساعدة لواجهات API ---

@app.route('/api/track_page_view', methods=['POST'])
@login_required
def track_page_view():
    data = request.get_json()
    if data and data.get('duration'):
        new_log = PageViewLog(
            user_id=current_user.id,
            url=data.get('url'),
            duration_seconds=int(data.get('duration'))
        )
        db.session.add(new_log)
        db.session.commit()
    return jsonify({'status': 'success'})

@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)


# ... (Add all your other routes: edit_profile, list_courses, etc.) ...

# --- Admin action routes ---
@app.route('/admin/user/approve/<int:user_id>')
@login_required
@admin_required
def approve_user(user_id):
    user = db.session.get(User, user_id)
    if user:
        user.status = 'active'; db.session.commit()
        flash(f'تم تفعيل حساب الطالب {user.full_name} بنجاح.', 'success')
    return redirect(url_for('user.index_view'))

@app.route('/admin/user/reject/<int:user_id>')
@login_required
@admin_required
def reject_user(user_id):
    user = db.session.get(User, user_id)
    if user:
        db.session.delete(user); db.session.commit()
        flash(f'تم رفض وحذف حساب الطالب {user.full_name}.', 'warning')
    return redirect(url_for('user.index_view'))

# --- 8. تشغيل الخادم ---
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    app.run(debug=True)