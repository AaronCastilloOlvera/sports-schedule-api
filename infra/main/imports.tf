# Adopta el front que ya existía, sin recrearlo. Solo actúa en el primer apply; después se puede borrar este archivo.
import {
  to = aws_s3_bucket.front
  id = "sports-schedule-frontend"
}

import {
  to = aws_s3_bucket_public_access_block.front
  id = "sports-schedule-frontend"
}

import {
  to = aws_s3_bucket_policy.front
  id = "sports-schedule-frontend"
}

import {
  to = aws_cloudfront_origin_access_control.front
  id = "ER8IMU7384DX5"
}

import {
  to = aws_cloudfront_distribution.front
  id = "E222MP48EFJG2U"
}
