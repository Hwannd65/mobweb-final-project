from datetime import datetime, time, timedelta

from django.shortcuts import render, get_object_or_404, redirect
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse, Http404
from django.views.decorators.cache import never_cache
from django.utils import timezone
from django.db.models import Q, Count, Exists, OuterRef, Value, BooleanField
from django.db.models.functions import Coalesce
from django.db import transaction
from django.utils.cache import patch_vary_headers
from .models import Comment, PhotoEvidence, Post, Recommendation, RoomState, STUDY_ROOM
from .room_service import photo_request
from .forms import PostForm
from rest_framework import serializers, viewsets, status
from rest_framework.permissions import IsAuthenticatedOrReadOnly, IsAuthenticated
from rest_framework.decorators import action
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied as APIPermissionDenied
from django.core.exceptions import PermissionDenied
from .permissions import CanAccessPosts, IsAuthorOrReadOnly
from .serializers import PostSerializer, PostSearchSerializer, CommentSerializer


class ImageContentNegotiation(DefaultContentNegotiation):
    def select_renderer(self, request, renderers, format_suffix=None):
        # FileResponse determines the stored image's MIME type. DRF only renders errors.
        return renderers[0], renderers[0].media_type


def by_photo_date(queryset, day=None):
    queryset = queryset.annotate(photo_date=Coalesce(
        'photoevidence__sample_at', 'published_date', 'created_date',
    ))
    if day is not None:
        zone = timezone.get_default_timezone()
        start = datetime.combine(day, time.min, tzinfo=zone)
        end = start + timedelta(days=1)
        queryset = queryset.filter(photo_date__gte=start, photo_date__lt=end)
    return queryset.order_by('-photo_date', '-pk')


@staff_member_required
@never_cache
def post_list(request):
    posts = Post.objects.filter(published_date__lte=timezone.now()).select_related('photoevidence__incident')
    requested_day = request.GET.get('day', '')
    params = PostSearchSerializer(data={'day': requested_day} if requested_day else {})
    valid = params.is_valid()
    day = params.validated_data.get('day') if valid else None
    return render(request, 'blog/post_list.html', {
        'posts': by_photo_date(posts, day) if valid else posts.none(),
        'selected_day': day.isoformat() if day else '',
        'date_invalid': not valid,
    })

@staff_member_required
@never_cache
def post_detail(request, pk):
    post = get_object_or_404(Post.objects.select_related('photoevidence__incident'), pk=pk)
    return render(request, 'blog/post_detail.html', {'post': post})

@staff_member_required
def post_new(request):
    if request.method == "POST":
        form = PostForm(request.POST)
        if form.is_valid():
            post = form.save(commit=False)
            post.author = request.user
            post.published_date = timezone.now()
            post.save()
            return redirect('post_detail', pk=post.pk)
    else:
        form = PostForm()
    return render(request, 'blog/post_edit.html', {'form': form})

@staff_member_required
def post_edit(request, pk):
    post = get_object_or_404(Post, pk=pk)
    if post.author_id != request.user.pk:
        raise PermissionDenied
    if request.method == "POST":
        form = PostForm(request.POST, instance=post)
        if form.is_valid():
            post = form.save(commit=False)
            post.author = request.user
            post.published_date = timezone.now()
            post.save()
            return redirect('post_detail', pk=post.pk)
    else:
        form = PostForm(instance=post)
    return render(request, 'blog/post_edit.html', {'form': form})

@staff_member_required
def js_test(request):
    return render(request, 'blog/js_test.html', {})

class IntruderImage(viewsets.ModelViewSet):
    queryset = Post.objects.select_related('author', 'photoevidence__incident')
    serializer_class = PostSerializer
    permission_classes = [IsAuthenticatedOrReadOnly, IsAuthorOrReadOnly]

    def get_permissions(self):
        return [CanAccessPosts(), *super().get_permissions()]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        # The same post list has a different "my recommendation" flag for each token.
        patch_vary_headers(response, ['Authorization', 'Cookie'])
        response['Cache-Control'] = 'private, no-store'
        return response

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        response['X-PhotoBlog-Search'] = '1'
        response['X-PhotoBlog-Sort'] = request.query_params.get('sort', 'newest')
        return response

    def get_queryset(self):
        queryset = super().get_queryset().annotate(
            recommendation_count=Count('recommendations', distinct=True),
            comment_count=Count('comments', distinct=True),
        )
        if self.request.user.is_authenticated:
            mine = Recommendation.objects.filter(post_id=OuterRef('pk'), user=self.request.user)
            queryset = queryset.annotate(is_recommended=Exists(mine))
        else:
            queryset = queryset.annotate(is_recommended=Value(False, output_field=BooleanField()))
        if self.action != 'list':
            return queryset
        params = PostSearchSerializer(data=self.request.query_params)
        params.is_valid(raise_exception=True)
        keyword = params.validated_data['search']
        field = params.validated_data['search_field']
        order = params.validated_data['sort']
        day = params.validated_data.get('day')
        # Only these public sort names can select database ordering fields.
        orderings = {
            'newest': ('-created_date', '-pk'),
            'oldest': ('created_date', 'pk'),
            'recommendations': ('-recommendation_count', '-created_date', '-pk'),
            'comments': ('-comment_count', '-created_date', '-pk'),
        }
        if day is not None or order == 'photo_date':
            queryset = by_photo_date(queryset, day)
        else:
            queryset = queryset.order_by(*orderings[order])
        if not keyword:
            return queryset
        # These field names are chosen by the server, never interpolated from user input.
        conditions = {
            'author': Q(author__username__icontains=keyword),
            'title': Q(title__icontains=keyword),
        }
        return queryset.filter(conditions[field])

    def perform_create(self, serializer):
        # Client-supplied author IDs cannot impersonate another user.
        serializer.save(author=self.request.user, published_date=timezone.now())

    def create(self, request, *args, **kwargs):
        field = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
        if 'photo_request_id' not in request.data:
            if not settings.STUDYROOM_ALLOW_UNREQUESTED_PHOTOS:
                raise serializers.ValidationError({'photo_request_id': '승인된 사진 요청 ID가 필요합니다.'})
            return super().create(request, *args, **kwargs)
        try:
            request_id = field.run_validation(request.data['photo_request_id'])
        except serializers.ValidationError as error:
            raise serializers.ValidationError({'photo_request_id': error.detail}) from error
        return self._attach_evidence(request_id)

    def _attach_evidence(self, request_id):
        post = None
        try:
            with transaction.atomic():
                get_object_or_404(RoomState.objects.select_for_update(), room=STUDY_ROOM)
                evidence = get_object_or_404(PhotoEvidence, pk=request_id)
                if evidence.post_id is not None:
                    return Response(self.get_serializer(evidence.post).data)
                if timezone.now() >= evidence.expires_at:
                    return Response({'detail': '사진 요청이 만료되었습니다.'}, status=status.HTTP_410_GONE)
                data = {key: self.request.data[key] for key in ('title', 'text', 'image') if key in self.request.data}
                details = photo_request(evidence)
                data.setdefault('title', details['reason'])
                data.setdefault('text', f"sample_id={details['sample_id']}")
                upload = self.get_serializer(data=data)
                upload.is_valid(raise_exception=True)
                if upload.validated_data['image'].image.format != 'JPEG':
                    raise serializers.ValidationError({'image': 'JPEG 이미지가 필요합니다.'})
                post = Post(author=self.request.user, published_date=timezone.now(), **upload.validated_data)
                post.save()
                evidence.post = post
                evidence.save(update_fields=('post',))
                response_data = self.get_serializer(post).data
        except Exception:
            if post is not None and post.image._committed:
                post.image.delete(save=False)
            raise
        return Response(response_data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'], content_negotiation_class=ImageContentNegotiation)
    def image(self, request, pk=None):
        image = self.get_object().image
        if not image:
            raise Http404
        try:
            return FileResponse(image.open('rb'))
        except FileNotFoundError as error:
            raise Http404 from error

    @action(detail=True, methods=['put', 'delete'], permission_classes=[IsAuthenticated])
    def recommendation(self, request, pk=None):
        post = self.get_object()
        if request.method == 'PUT':
            Recommendation.objects.get_or_create(post=post, user=request.user)
        else:
            Recommendation.objects.filter(post=post, user=request.user).delete()
        return Response({
            'id': post.pk,
            'recommendation_count': post.recommendations.count(),
            'is_recommended': post.recommendations.filter(user=request.user).exists(),
        })

    @action(detail=True, methods=['get', 'post'], permission_classes=[IsAuthenticatedOrReadOnly])
    def comments(self, request, pk=None):
        post = self.get_object()
        if request.method == 'GET':
            comments = post.comments.select_related('author').all()
            serializer = CommentSerializer(comments, many=True, context={'request': request})
            return Response(serializer.data)
        serializer = CommentSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        serializer.save(post=post, author=request.user)
        return Response({**serializer.data, 'comment_count': post.comments.count()},
                        status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['delete'], url_path=r'comments/(?P<comment_pk>\d+)',
            permission_classes=[IsAuthenticated])
    def comment_detail(self, request, pk=None, comment_pk=None):
        post = self.get_object()
        comment = get_object_or_404(Comment, pk=comment_pk, post=post)
        if comment.author_id != request.user.pk:
            raise APIPermissionDenied('본인이 작성한 댓글만 삭제할 수 있습니다.')
        comment.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
